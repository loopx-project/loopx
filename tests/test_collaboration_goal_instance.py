import hashlib
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from loopx.capabilities.manager_context import (
    ENTRY_SCHEMA,
    INSTRUCTION,
    _hash,
    _root,
    _write,
    acknowledge,
    deliver,
    POLICY_SCHEMA,
    register_ingress,
)
from loopx.capabilities.manager_context.roundtrip import (
    ReturnResolutionBlocked,
    drain,
    report,
)
from loopx.capabilities.manager_context.tracking import query
from loopx.chat_store import ChatSessionStore
from loopx.collaboration_mcp import register_collaboration_tools
from loopx.control_plane.collaboration.peers import read_inbox, request
from loopx.control_plane.goals.source_session_registry_state import guard_path
from loopx.control_plane.projects.registry_codec import (
    source_session_registry_transaction,
)
from loopx.file_lock import exclusive_cross_runtime_file_lock


INSTANCE_A = "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
INSTANCE_B = "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
RETURN_ADMISSION_SECONDS = 60


@pytest.mark.skipif(os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"),
                   reason="result file snapshots require POSIX no-follow directory opens")
def test_exact_result_files_retain_original_route_and_refuse_a_recreated_workspace(tmp_path):
    from loopx.control_plane.collaboration.goal_instance_scope import collaboration_goal_scope
    from loopx.control_plane.collaboration.result_files import snapshot_result_files
    from loopx.control_plane.collaboration.inbox import _entry, record_result
    from loopx.capabilities.manager_context.roundtrip import _route

    registry = _create_source_registry(tmp_path)
    store, _, receipt = _external_manager_request(tmp_path, registry)
    calls = []

    class Sender:
        supports_result_files = True

        def __call__(self, route, session, turn, text):
            calls.append(route)
            return {"reply_verified": True, "verification_performed": True}

    sender = Sender()
    drain(tmp_path, registry, store, sender)
    (tmp_path / "result.bin").write_bytes(b"exact-instance result")
    with collaboration_goal_scope(registry, goal_id="delivery", agents=("builder",), caller_goal_ref=receipt["goal_ref"]) as scope:
        row = _entry(tmp_path, "delivery", "builder", receipt["request_id"], scope=scope)
        route = _route(tmp_path, row, scope=scope)
        attachments = snapshot_result_files(tmp_path, scope, ["result.bin"])
        record_result(tmp_path, row, "conclusion", "The file is ready.", scope=scope, route=route,
                      update_id="file-ready", attachments=attachments)
    drain(tmp_path, registry, store, sender)
    assert len(calls) == 2 and calls[-1]["result_attachments"] == attachments
    assert calls[-1]["goal_ref"] == receipt["goal_ref"]
    assert calls[-1]["source_id"] == route["source_id"]
    assert "result_attachments" not in route
    assert drain(tmp_path, registry, store, sender) == 0
    _recreate(registry)
    with collaboration_goal_scope(registry, goal_id="delivery", agents=("builder",), caller_goal_ref=receipt["goal_ref"]) as scope:
        with pytest.raises(ValueError, match="instance changed"):
            snapshot_result_files(tmp_path, scope, ["result.bin"])


def _source_payload(root: Path, instance_id: str) -> dict:
    return {
        "profile_id": "source_session_v1",
        "goals": [
            {
                "id": "delivery",
                "repo": str(root),
                "status": "active",
                "goal_instance_id": instance_id,
                "coordination": {
                    "registered_agents": ["builder", "reviewer"],
                },
            }
        ],
        "session_bindings": [],
        "session_receipts": [],
        "lifetime_receipts": [],
    }


def _create_source_registry(root: Path) -> Path:
    registry = root / ".loopx" / "registry.json"
    with source_session_registry_transaction(
        registry,
        operation="test_create_source_registry",
        create=lambda: _source_payload(root, INSTANCE_A),
    ) as transaction:
        transaction.commit(transaction.payload_copy())
    return registry


def _http_snapshot(root, registry, session_id):
    import http.client
    from types import SimpleNamespace
    from loopx.chat_server import ChatHTTPServer, ChatRequestHandler

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.verbose = False
    server.registry_path, server.runtime_root = registry, root
    server.chat_store = ChatSessionStore(root)
    # These fixtures script Host liveness; the real HTTP/store projection below
    # tests collaboration lifetime and receipts, not exited-process recovery.
    server.runtime_controller = SimpleNamespace(
        coordination_runtime_root=root,
        recover_exited_turn=lambda _session_id: None, close=lambda: None,
    )
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    connection = http.client.HTTPConnection(*server.server_address, timeout=10)
    try:
        connection.request("GET", f"/api/chat/sessions/{session_id}")
        response = connection.getresponse()
        snapshot = json.loads(response.read())
        assert response.status == 200
        return snapshot
    finally:
        connection.close()
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


def _recreate(registry: Path, *, repo: Path | None = None) -> None:
    with exclusive_cross_runtime_file_lock(
        guard_path(registry, "delivery"),
        operation="test_recreate_goal",
    ):
        with source_session_registry_transaction(
            registry,
            operation="test_recreate_goal_registry",
        ) as transaction:
            payload = transaction.payload_copy()
            payload["goals"][0]["goal_instance_id"] = INSTANCE_B
            if repo is not None:
                payload["goals"][0]["repo"] = str(repo)
            transaction.commit(payload)


def _brief(purpose: str) -> dict:
    return {
        "schema_version": "collaboration_brief_v0",
        "purpose": purpose,
        "context": "Use the current Goal instance only.",
        "constraints": ["Do not infer continuity from the Goal alias."],
        "inputs": [],
        "acceptance": ["The result remains bound to its originating instance."],
        "return_requirement": "Return one evidence-backed conclusion.",
    }


def _manager_request(root: Path, registry: Path, *, channel="manager", complete=True):
    store = ChatSessionStore(root)
    session = store.create_session(
        goal_id="loopx-manager" if channel == "manager" else "delivery",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="fixture",
        channel_id=channel,
    )
    turn, _ = store.create_turn(
        session["session_id"],
        client_turn_id="owner-request",
        message="Check the current delivery plan.",
        origin="web",
    )
    receipt = deliver(
        root,
        registry,
        session=session,
        turn=turn,
        request={
            "goal_id": "delivery",
            "agent_id": "builder",
            "brief": _brief("Check the delivery plan"),
        },
    )
    if not complete:
        return store, session, receipt
    store.update_turn(
        session["session_id"],
        turn["turn_id"],
        status="completing",
        response={
            "message": "Delegated",
            "context_handoff_receipt": receipt,
        },
    )
    store.finalize_managed_turn_completion(
        session["session_id"],
        turn["turn_id"],
    )
    return store, session, receipt


def test_exact_scheduled_steward_return_recovers_in_original_app(tmp_path, monkeypatch):
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime
    from loopx.capabilities.manager_context import _hash
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry = _create_source_registry(tmp_path)
    state_file = tmp_path / "active.md"
    state_file.write_text("# Isolated delivery Goal\n")
    initialize_canonical_authority(tmp_path, "delivery",
        build_todo_runtime_shadow_projection(goal_id="delivery", todos=[], handoff_mode="soft_claim"),
        state_path=state_file, provider="sqlite")
    context = {
        "kind": "bound_steward", "project_ref": "a" * 24, "workspace_path": str(tmp_path),
        "audience": "bound_owner", "grant": "portfolio_read", "binding_id": "b" * 24, "source_ref": "c" * 24,
        "provider_ref": "d" * 24, "operator_ref": "e" * 24, "goal_ids": [],
    }
    store = ChatSessionStore(tmp_path)
    channel = f"manager.external.native.{context['binding_id']}.{context['source_ref']}"
    session = store.create_session(goal_id="loopx-manager", agent_id="codex", adapter_kind="codex_app_server",
        upstream_thread_id="fixture", channel_id=channel, steward_context=context)
    session_id = session["session_id"]
    accepted = store.accept_managed_turn(session_id, client_turn_id="native-advance",
        message="Advance the currently admitted native LoopX work.", origin="native_loopx", loopx_execution=True)
    turn = accepted.turn
    target = {"goal_id": "delivery", "agent_id": "builder"}
    _write(_root(tmp_path) / "policy.json", {"schema_version": POLICY_SCHEMA, "sources": {
        channel: {"sender_ids": [context["operator_ref"]], "targets": [target]},
    }})
    register_ingress(tmp_path, session_id=session_id, client_turn_id=turn["client_turn_id"], channel=channel,
        sender_id=context["operator_ref"], message=turn["message"],
        source_id="native_steward:steward:advance", origin="native_loopx")
    receipt = deliver(tmp_path, registry, session=session, turn=turn, request=target, source_store=store)
    turn_id, rid, goal_ref = turn["turn_id"], receipt["request_id"], receipt["goal_ref"]
    store.update_turn(session_id, turn_id, status="completing",
        response={"message": "Delegated", "context_handoff_receipt": receipt})
    store.finalize_managed_turn_completion(session_id, turn_id)
    acknowledge(tmp_path, "delivery", "builder", rid, "adopt", "Accepted",
        registry=registry, caller_goal_ref=goal_ref)
    report(tmp_path, "delivery", "builder", rid, "conclusion", "Verified the original delivery.",
        registry=registry, caller_goal_ref=goal_ref)
    message_id = f"handoff.{_hash([rid, 'conclusion'])}"
    saved = store.append_message(session_id, role="agent", turn_id=turn_id, origin="manager_followup",
        text=f"Verified the original delivery.\n\n处理结论 · builder · 委托 {rid[:8]}", message_id=message_id)
    state_path = _root(tmp_path) / "replies" / rid / "conclusion.delivery.json"
    _write(state_path, {"status": "retry_pending", "attempts": 1,
        "error": "return_transport_unavailable", "goal_ref": goal_ref})

    restarted = ChatSessionStore(tmp_path)
    assert drain(tmp_path, registry, restarted, None) == 1
    after = state_path.read_bytes()
    state = json.loads(after)
    assert state["status"] == "delivered" and state["goal_ref"] == goal_ref
    assert state["message_id"] == message_id and state["delivered_at"] == saved["created_at"]
    assert "provider_receipt" not in state and "reply_verified" not in state
    snapshot = _http_snapshot(tmp_path, registry, session_id)
    returned = [row for row in snapshot["messages"] if row.get("origin") == "manager_followup"]
    assert len(returned) == 1 and returned[0]["message_id"] == saved["message_id"]
    assert returned[0]["text"] == saved["text"] and returned[0]["turn_id"] == turn_id
    assert returned[0]["return_delivery"]["status"] == "delivered"
    assert drain(tmp_path, registry, restarted, None) == 0
    assert state_path.read_bytes() == after


def _external_manager_request(root: Path, registry: Path):
    store = ChatSessionStore(root)
    session = store.create_session(
        goal_id="loopx-manager",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="fixture",
        channel_id="manager.external.fixture",
    )
    turn, _ = store.create_turn(
        session["session_id"],
        client_turn_id="owner-request",
        message="Check the current delivery plan.",
        origin="lark",
    )
    target = {"goal_id": "delivery", "agent_id": "builder"}
    _write(
        _root(root) / "policy.json",
        {
            "schema_version": POLICY_SCHEMA,
            "sources": {
                session["channel_id"]: {
                    "sender_ids": ["owner"],
                    "targets": [target],
                }
            },
        },
    )
    register_ingress(
        root,
        session_id=session["session_id"],
        client_turn_id=turn["client_turn_id"],
        channel=session["channel_id"],
        sender_id="owner",
        message=turn["message"],
        source_id="lark:source",
    )
    receipt = deliver(
        root,
        registry,
        session=session,
        turn=turn,
        request=target,
    )
    store.update_turn(
        session["session_id"],
        turn["turn_id"],
        status="completing",
        response={
            "message": "Delegated",
            "context_handoff_receipt": receipt,
        },
    )
    store.finalize_managed_turn_completion(
        session["session_id"],
        turn["turn_id"],
    )
    acknowledge(
        root,
        "delivery",
        "builder",
        receipt["request_id"],
        "adopt",
        "Work in A.",
        registry=registry,
        caller_goal_ref=receipt.get("goal_ref"),
    )
    report(
        root,
        "delivery",
        "builder",
        receipt["request_id"],
        "conclusion",
        "A completed its bounded review.",
        registry=registry,
        caller_goal_ref=receipt.get("goal_ref"),
    )
    return store, session, receipt


@pytest.mark.parametrize("exact", [False, True])
@pytest.mark.parametrize("external", [False, True], ids=["private", "external"])
def test_original_receipt_conflict_readback_recovers_the_same_result(tmp_path, exact, external):
    if exact:
        registry = _create_source_registry(tmp_path)
    else:
        registry = tmp_path / "registry.json"
        registry.write_text(json.dumps({"goals": [{
            "id": "delivery", "repo": str(tmp_path), "status": "active",
            "coordination": {"registered_agents": ["builder", "reviewer"]},
        }]}), encoding="utf-8")
    if external:
        store, session, receipt = _external_manager_request(tmp_path, registry)
    else:
        store, session, receipt = _manager_request(tmp_path, registry)
        acknowledge(tmp_path, "delivery", "builder", receipt["request_id"], "adopt",
                    "Checking the public input.", registry=registry,
                    caller_goal_ref=receipt.get("goal_ref"))
        report(tmp_path, "delivery", "builder", receipt["request_id"], "conclusion",
               "A completed its bounded review.", registry=registry,
               caller_goal_ref=receipt.get("goal_ref"))
    rid = receipt["request_id"]
    original = store.turn_for_client(session["session_id"], "owner-request")
    store.append_message(session["session_id"], role="user", text=original["message"],
                         turn_id=original["turn_id"], message_id="original-owner-request")
    original_response = original["response"]
    store.update_turn(session["session_id"], original["turn_id"], response={
        **original_response, "context_handoff_receipt": {
            **receipt, "request_id": "f" * 64, "agent_id": "reviewer",
        },
    })
    result_path = _root(tmp_path) / "replies" / rid / "conclusion.json"
    result_bytes = result_path.read_bytes()
    sends = []

    def sender(route, source_session, source_turn, text):
        sends.append((route, source_session, source_turn, text))
        return {"reply_verified": True, "idempotency_key": "sha256:" + "a" * 64}

    admitted_at = datetime(2026, 9, 28, tzinfo=timezone.utc)
    assert drain(tmp_path, registry, store, sender, now=admitted_at) == (0 if exact else 1)
    assert sends == []
    state_path = result_path.with_name("conclusion.delivery.json")
    if exact:
        assert not state_path.exists(), "an unproved exact request grants no receipt mutation"
    else:
        state = json.loads(state_path.read_text())
        assert state["status"] == "retry_pending"
        assert state["error"] == "initial_delivery_receipt_unavailable"
        before = state_path.read_bytes()
        assert drain(tmp_path, registry, store, sender,
                     now=admitted_at + timedelta(seconds=1)) == 0
        assert state_path.read_bytes() == before
    assert not any(m.get("origin") == "manager_followup"
                   for m in store.session_snapshot(session["session_id"])["messages"])
    # Only this disposable host fixture restores its original committed source.
    store.update_turn(session["session_id"], original["turn_id"], response=original_response)
    if not exact and not external:
        snapshot = _http_snapshot(tmp_path, registry, session["session_id"])
        request = next(m["collaboration"] for m in snapshot["messages"]
                       if m.get("collaboration", {}).get("request_id") == rid)
        assert request["returns"][0]["error"] == "initial_delivery_receipt_unavailable"
    assert drain(tmp_path, registry, store, sender,
                 now=admitted_at + timedelta(seconds=11)) == 1
    assert len(sends) == int(external)
    if external:
        assert sends[0][0]["request_id"] == rid
        assert sends[0][1]["session_id"] == session["session_id"]
        assert sends[0][2]["turn_id"] == original["turn_id"]
    assert result_path.read_bytes() == result_bytes
    assert drain(tmp_path, registry, store, sender,
                 now=admitted_at + timedelta(days=1)) == 0
    messages = [m for m in _http_snapshot(tmp_path, registry, session["session_id"])["messages"]
                if m.get("origin") == "manager_followup"]
    assert len(messages) == 1 and messages[0]["turn_id"] == original["turn_id"]
    assert messages[0]["return_delivery"]["status"] == "delivered"


def test_recreated_goal_cannot_observe_or_mutate_prior_instance_requests(
    tmp_path: Path,
) -> None:
    registry = _create_source_registry(tmp_path)
    _, _, receipt = _manager_request(tmp_path, registry)
    goal_ref_a = receipt["goal_ref"]

    first = read_inbox(
        tmp_path,
        registry,
        "delivery",
        "builder",
        caller_goal_ref=goal_ref_a,
    )
    assert [item["request_id"] for item in first["items"]] == [
        receipt["request_id"]
    ]
    acknowledge(
        tmp_path,
        "delivery",
        "builder",
        receipt["request_id"],
        "adopt",
        "Work in A.",
        registry=registry,
        caller_goal_ref=goal_ref_a,
    )

    _recreate(registry)

    assert read_inbox(
        tmp_path,
        registry,
        "delivery",
        "builder",
    )["items"] == []
    with pytest.raises((FileNotFoundError, ValueError)):
        acknowledge(
            tmp_path,
            "delivery",
            "builder",
            receipt["request_id"],
            "reject",
            "B must not mutate A.",
            registry=registry,
        )


def test_inbox_read_rejects_recreation_before_response_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.collaboration import links

    registry = _create_source_registry(tmp_path)
    input_path = tmp_path / "input.txt"
    input_path.write_text("instance A", encoding="utf-8")
    brief = {
        **_brief("Read only the originating instance"),
        "inputs": [
            {
                "ref": input_path.name,
                "description": "Instance-bound input",
                "sha256": hashlib.sha256(input_path.read_bytes()).hexdigest(),
            }
        ],
    }
    receipt = request(
        tmp_path,
        registry,
        "delivery",
        "builder",
        "reviewer",
        "read-before-recreation",
        brief,
    )
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    (replacement / input_path.name).write_text("instance B", encoding="utf-8")
    read_work = links.receiver_work_observations

    def recreate_before_input_read(root, registry_path, items):
        rendered = read_work(root, registry_path, items)
        _recreate(registry, repo=replacement)
        return rendered

    monkeypatch.setattr(links, "receiver_work_observations", recreate_before_input_read)

    with pytest.raises(ValueError, match="historical_mutation_forbidden"):
        read_inbox(
            tmp_path,
            registry,
            "delivery",
            "reviewer",
            caller_goal_ref={
                "goal_id": "delivery",
                "goal_instance_id": INSTANCE_A,
            },
        )

    assert not (_root(tmp_path) / "reads" / f"{receipt['request_id']}.json").exists()


@pytest.mark.parametrize("interruption", ["enrichment_failure", "goal_recreation"])
def test_inbox_read_does_not_commit_peer_return_before_response_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interruption: str,
) -> None:
    from loopx.control_plane.collaboration import links
    from loopx.control_plane.collaboration.peers import return_result

    registry = _create_source_registry(tmp_path)
    receipt = request(
        tmp_path,
        registry,
        "delivery",
        "builder",
        "reviewer",
        "return-before-response",
        _brief("Return only after a successful read"),
    )
    goal_ref = {
        "goal_id": "delivery",
        "goal_instance_id": INSTANCE_A,
    }
    read_inbox(
        tmp_path,
        registry,
        "delivery",
        "reviewer",
        caller_goal_ref=goal_ref,
    )
    acknowledge(
        tmp_path,
        "delivery",
        "reviewer",
        receipt["request_id"],
        "adopt",
        "Review the current instance.",
        registry=registry,
        caller_goal_ref=goal_ref,
    )
    return_result(
        tmp_path,
        "delivery",
        "reviewer",
        receipt["request_id"],
        "Review complete.",
        registry=registry,
        caller_goal_ref=goal_ref,
    )

    # A real incoming input requires Host enrichment before the peer read commits.
    input_path = tmp_path / "input.txt"
    input_path.write_text("Current instance input", encoding="utf-8")
    incoming_brief = {
        **_brief("Inspect the current input before acknowledging peer delivery"),
        "inputs": [{"ref": input_path.name, "description": "Current source input"}],
    }
    request(tmp_path, registry, "delivery", "reviewer", "builder", "read-input", incoming_brief)

    def interrupt_response(*_args):
        if interruption == "goal_recreation":
            _recreate(registry)
            return None
        raise RuntimeError("response enrichment failed")

    monkeypatch.setattr(links, "receiver_work_observations", interrupt_response)

    expected_error = ValueError if interruption == "goal_recreation" else RuntimeError
    expected_message = (
        "historical_mutation_forbidden"
        if interruption == "goal_recreation"
        else "response enrichment failed"
    )
    with pytest.raises(expected_error, match=expected_message):
        read_inbox(
            tmp_path,
            registry,
            "delivery",
            "builder",
            caller_goal_ref=goal_ref,
        )

    delivery = (
        _root(tmp_path) / "replies" / receipt["request_id"] / "conclusion.delivery.json"
    )
    assert not delivery.exists()


def test_historical_request_does_not_borrow_work_from_recreated_goal(tmp_path, monkeypatch):
    from loopx.control_plane.collaboration import links

    registry = _create_source_registry(tmp_path)
    _, _, receipt = _manager_request(tmp_path, registry)
    reads = []

    def current_work(**kwargs):
        reads.append(kwargs["goal_id"])
        return {"ok": True, "todos": [{"todo_id": "todo_reused_work",
            "claimed_by": "builder", "status": "done", "text": "Work from the new Goal"}]}

    monkeypatch.setattr(links, "list_goal_todos", current_work)
    links.link(tmp_path, registry, "delivery", "builder", receipt["request_id"],
               ["todo_reused_work"], [])
    _recreate(registry)
    reads.clear()
    row = query(tmp_path, registry, goal_ids=["delivery"], owner_scope=True,
                request_id=receipt["request_id"])["rows"][0]
    assert row["linked_todos"] == [{"todo_id": "todo_reused_work", "status": "unknown",
        "title": None, "source": "core_todo_unavailable_or_owner_changed"}]
    assert reads == []


def test_late_prior_instance_result_returns_only_to_its_saved_conversation(
    tmp_path: Path,
) -> None:
    registry = _create_source_registry(tmp_path)
    store, session, receipt = _manager_request(tmp_path, registry)
    goal_ref_a = receipt["goal_ref"]
    acknowledge(
        tmp_path,
        "delivery",
        "builder",
        receipt["request_id"],
        "adopt",
        "Work in A.",
        registry=registry,
        caller_goal_ref=goal_ref_a,
    )
    _recreate(registry)

    report(
        tmp_path,
        "delivery",
        "builder",
        receipt["request_id"],
        "conclusion",
        "A completed its bounded review.",
        registry=registry,
        caller_goal_ref=goal_ref_a,
    )
    assert drain(tmp_path, registry, store, None) == 1
    returned = [
        item
        for item in store.messages(session["session_id"])
        if item.get("origin") == "manager_followup"
    ]
    assert len(returned) == 1
    assert "A completed its bounded review." in returned[0]["text"]
    state = json.loads(
        (
            _root(tmp_path)
            / "replies"
            / receipt["request_id"]
            / "conclusion.delivery.json"
        ).read_text(encoding="utf-8")
    )
    assert state["status"] == "delivered"
    assert state["goal_ref"] == goal_ref_a

    rows = query(
        tmp_path,
        registry,
        goal_ids=["delivery"],
        owner_scope=True,
        request_id=receipt["request_id"],
    )["rows"]
    assert rows[0]["goal_ref"] == goal_ref_a
    with pytest.raises((FileNotFoundError, ValueError)):
        report(
            tmp_path,
            "delivery",
            "builder",
            receipt["request_id"],
            "conclusion",
            "B cannot replace A's result.",
            registry=registry,
        )


def test_same_peer_operation_id_is_distinct_after_goal_recreation(
    tmp_path: Path,
) -> None:
    registry = _create_source_registry(tmp_path)
    first = request(
        tmp_path,
        registry,
        "delivery",
        "builder",
        "reviewer",
        "review-one",
        _brief("Review A"),
    )
    _recreate(registry)
    second = request(
        tmp_path,
        registry,
        "delivery",
        "builder",
        "reviewer",
        "review-one",
        _brief("Review B"),
    )

    assert first["request_id"] != second["request_id"]
    current = read_inbox(tmp_path, registry, "delivery", "reviewer")
    assert [item["request_id"] for item in current["items"]] == [
        second["request_id"]
    ]


def test_exact_inbox_cursor_cannot_cross_goal_recreation(tmp_path: Path) -> None:
    registry = _create_source_registry(tmp_path)
    for index in range(21):
        request(
            tmp_path,
            registry,
            "delivery",
            "builder",
            "reviewer",
            f"review-a-{index}",
            _brief(f"Review A item {index}"),
        )
    first = read_inbox(tmp_path, registry, "delivery", "reviewer")
    assert first["has_more"]

    _recreate(registry)

    with pytest.raises(ValueError, match="cursor scope mismatch"):
        read_inbox(
            tmp_path,
            registry,
            "delivery",
            "reviewer",
            cursor=first["next_cursor"],
        )


def test_exact_return_single_flight_outlives_admission_without_holding_lifetime(
    tmp_path: Path,
) -> None:
    registry = _create_source_registry(tmp_path)
    store, _, receipt = _external_manager_request(tmp_path, registry)
    admitted_at = datetime(2026, 9, 28, tzinfo=timezone.utc)

    entered = threading.Event()
    release = threading.Event()

    class Transport:
        calls = 0

        def __call__(self, *_args):
            self.calls += 1
            if self.calls == 1:
                entered.set()
                assert release.wait(timeout=5)
            return {
                "reply_verified": True,
                "idempotency_key": "sha256:provider-proof",
            }

    transport = Transport()
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(
            drain,
            tmp_path,
            registry,
            store,
            transport,
            now=admitted_at,
        )
        assert entered.wait(timeout=5)
        _recreate(registry)
        second = executor.submit(
            drain,
            tmp_path,
            registry,
            store,
            transport,
            now=admitted_at
            + timedelta(seconds=RETURN_ADMISSION_SECONDS + 1),
        )
        assert second.result(timeout=5) == 0
        release.set()
        assert first.result(timeout=5) == 1

    assert transport.calls == 1
    state = json.loads(
        (
            _root(tmp_path)
            / "replies"
            / receipt["request_id"]
            / "conclusion.delivery.json"
        ).read_text(encoding="utf-8")
    )
    assert state["status"] == "delivered"
    assert state["goal_ref"] == receipt["goal_ref"]
    assert "admission" not in state


def test_exact_external_return_does_not_resend_after_expired_unknown_admission(
    tmp_path: Path,
) -> None:
    registry = _create_source_registry(tmp_path)
    store, _, receipt = _external_manager_request(tmp_path, registry)
    admitted_at = datetime(2026, 9, 28, tzinfo=timezone.utc)
    state_path = (
        _root(tmp_path)
        / "replies"
        / receipt["request_id"]
        / "conclusion.delivery.json"
    )
    _write(
        state_path,
        {
            "status": "admitted",
            "goal_ref": receipt["goal_ref"],
            "admission": {
                "token": "interrupted-writer",
                "prior_status": "queued",
                "admitted_at": admitted_at.isoformat(),
                "expires_at": (
                    admitted_at
                    + timedelta(seconds=RETURN_ADMISSION_SECONDS)
                ).isoformat(),
            },
        },
    )

    class Transport:
        calls = 0

        def __call__(self, *_args):
            self.calls += 1
            return {
                "reply_verified": True,
                "idempotency_key": "sha256:unexpected-resend",
            }

    transport = Transport()
    assert (
        drain(
            tmp_path,
            registry,
            store,
            transport,
            now=admitted_at
            + timedelta(seconds=RETURN_ADMISSION_SECONDS + 1),
        )
        == 0
    )
    assert transport.calls == 0
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state == {
        "status": "explicit_unverified",
        "error": "provider_delivery_unverified",
        "goal_ref": receipt["goal_ref"],
    }


@pytest.mark.parametrize("verification_failure, terminal", [
    (None, False),
    ("route lookup temporarily unavailable", False),
    ("authorization service read timed out", False),
    ("initial reply read interrupted", False),
    ("original_route_unavailable", True),
    ("return_authorization_unavailable", True),
    ("initial_delivery_receipt_unavailable", True),
])
def test_exact_external_return_verifies_after_recreation_without_resend(
    tmp_path: Path, verification_failure: str | None, terminal: bool, monkeypatch,
) -> None:
    observations = []
    monkeypatch.setattr('loopx.usage_ping.observe_verified_return', lambda: observations.append('verified'))
    registry = _create_source_registry(tmp_path)
    store, _, receipt = _external_manager_request(tmp_path, registry)
    admitted_at = datetime(2026, 9, 28, tzinfo=timezone.utc)

    class Transport:
        send_calls = 0
        verify_calls = 0

        def send_with_attempt(
            self,
            _route,
            _session,
            _turn,
            _text,
            record_attempt,
        ):
            self.send_calls += 1
            record_attempt(
                {
                    "schema_version": "manager_return_delivery_attempt_v0",
                    "provider": "lark",
                    "message_ref": "om_exact_reply",
                    "intent_digest": "sha256:" + "a" * 64,
                    "provider_receipt": "sha256:" + "b" * 64,
                }
            )
            raise SystemExit("simulated sender crash after attempt persistence")

        def verify(self, *_args):
            self.verify_calls += 1
            if self.verify_calls == 1 and verification_failure is not None:
                if terminal:
                    raise ReturnResolutionBlocked(verification_failure, "Resolution blocked")
                raise RuntimeError(verification_failure)
            return {
                "ok": True,
                "verification_performed": True,
                "reply_verified": True,
            }

    transport = Transport()
    with pytest.raises(
        SystemExit,
        match="simulated sender crash after attempt persistence",
    ):
        drain(
            tmp_path,
            registry,
            store,
            transport,
            now=admitted_at,
        )
    first = json.loads(
        (
            _root(tmp_path)
            / "replies"
            / receipt["request_id"]
            / "conclusion.delivery.json"
        ).read_text(encoding="utf-8")
    )
    assert first["status"] == "admitted"
    assert first["attempt"]["message_ref"] == "om_exact_reply"
    assert first["goal_ref"] == receipt["goal_ref"]
    assert observations == []  # An unverified provider attempt is not a return.

    _recreate(registry)
    assert (
        drain(
            tmp_path,
            registry,
            store,
            transport,
            now=admitted_at
            + timedelta(seconds=RETURN_ADMISSION_SECONDS + 1),
        )
        == 1
    )
    assert transport.send_calls == 1
    assert transport.verify_calls == 1
    state_path = (
        _root(tmp_path) / "replies" / receipt["request_id"] / "conclusion.delivery.json"
    )
    if verification_failure is not None:
        failed = json.loads(state_path.read_text(encoding="utf-8"))
        assert failed["goal_ref"] == receipt["goal_ref"]
        assert failed["status"] == ("explicit_unverified" if terminal else "retry_pending")
        if terminal:
            assert failed["error"] == verification_failure
        else:
            assert failed["attempt"] == first["attempt"]
            # Another immediate pump must honor backoff, even after recreation.
            drain(tmp_path, registry, ChatSessionStore(tmp_path), transport,
                  now=admitted_at + timedelta(seconds=RETURN_ADMISSION_SECONDS + 1))
            assert transport.verify_calls == 1
        drain(tmp_path, registry, ChatSessionStore(tmp_path), transport,
              now=admitted_at + timedelta(days=1))
        assert transport.send_calls == 1
        assert transport.verify_calls == (1 if terminal else 2)
        if terminal:
            assert json.loads(state_path.read_text(encoding="utf-8")) == failed
            assert observations == []
            return
    state = json.loads(
        (
            _root(tmp_path)
            / "replies"
            / receipt["request_id"]
            / "conclusion.delivery.json"
        ).read_text(encoding="utf-8")
    )
    assert state["status"] == "delivered"
    assert state["goal_ref"] == receipt["goal_ref"]
    assert state["verification"] == "reconciled_after_restart"
    drain(tmp_path, registry, ChatSessionStore(tmp_path), transport, now=admitted_at + timedelta(days=2))
    assert observations == ['verified']


@pytest.mark.parametrize("exact", [False, True], ids=["legacy", "exact"])
@pytest.mark.parametrize("corrupt", [False, True], ids=["missing-registry", "malformed-registry"])
def test_unreadable_return_registry_preserves_the_original_attempt(tmp_path, monkeypatch, exact, corrupt):
    monkeypatch.setattr("loopx.usage_ping.observe_verified_return", lambda: None)
    registry = _create_source_registry(tmp_path)
    if not exact:
        registry.write_text(json.dumps({"goals": _source_payload(tmp_path, INSTANCE_A)["goals"]}))
    store, session, receipt = _external_manager_request(tmp_path, registry)
    state_path = _root(tmp_path) / "replies" / receipt["request_id"] / "conclusion.delivery.json"
    attempt = {
        "schema_version": "manager_return_delivery_attempt_v0", "provider": "lark",
        "message_ref": "om_original_result", "intent_digest": "sha256:" + "a" * 64,
        "provider_receipt": "sha256:" + "b" * 64,
    }
    calls = []

    class Transport:
        def send_with_attempt(self, route, _session, _turn, _text, record_attempt):
            assert not calls, "the original provider write must not be repeated"
            calls.append(("send", route["return_message_id"]))
            record_attempt(attempt)
            raise SystemExit("stopped after provider attempt")

        def verify(self, route, current_session, _turn, _text, saved_attempt):
            calls.append(("verify", route["return_message_id"]))
            assert current_session["session_id"] == session["session_id"]
            assert saved_attempt == attempt
            return {"verification_performed": True, "reply_verified": True}

    transport = Transport()
    started = datetime(2026, 9, 28, tzinfo=timezone.utc)
    with pytest.raises(SystemExit, match="stopped after provider attempt"):
        drain(tmp_path, registry, store, transport, now=started)
    original_state = state_path.read_bytes()
    original_messages = store.messages(session["session_id"])
    assert json.loads(original_state)["attempt"] == attempt
    (send,) = calls

    saved_registry = registry.with_suffix(".offline")
    registry.rename(saved_registry)
    later = started + timedelta(minutes=2)
    try:
        if corrupt:
            registry.write_text("[")
        with pytest.raises(ValueError if corrupt else FileNotFoundError):
            drain(tmp_path, registry, ChatSessionStore(tmp_path), transport, now=later)
        assert state_path.read_bytes() == original_state
        assert store.messages(session["session_id"]) == original_messages
        assert calls == [send]
    finally:
        saved_registry.replace(registry)

    restored = later + timedelta(minutes=1)
    assert drain(tmp_path, registry, ChatSessionStore(tmp_path), transport, now=restored) == 1
    assert drain(tmp_path, registry, ChatSessionStore(tmp_path), transport, now=restored) == 0
    assert calls == [("send", send[1]), ("verify", send[1])]
    snapshot = _http_snapshot(tmp_path, registry, session["session_id"])
    messages = [row for row in snapshot["messages"] if row.get("origin") == "manager_followup"]
    assert len(messages) == 1
    assert messages[0]["return_delivery"]["status"] == "delivered"
    assert attempt["message_ref"] not in json.dumps(messages)


def test_long_lived_mcp_keeps_its_captured_instance_after_recreation(
    tmp_path: Path,
) -> None:
    registry = _create_source_registry(tmp_path)
    _, _, receipt = _manager_request(tmp_path, registry)

    class Server:
        def __init__(self) -> None:
            self.tools = {}

        def tool(self, *, description: str | None = None):
            def register(function):
                self.tools[function.__name__] = function
                return function

            return register

    server = Server()
    register_collaboration_tools(
        server,
        tmp_path,
        registry,
        "delivery",
        "builder",
        tmp_path,
    )
    server.tools["assess_request"](
        receipt["request_id"],
        "adopt",
        "Work in A.",
    )
    _recreate(registry)

    assert server.tools["read_context"]()["items"] == []
    with pytest.raises(ValueError, match="historical_mutation_forbidden"):
        server.tools["link_work"](receipt["request_id"], evidence_ids=["sha256:" + "a" * 64])
    with pytest.raises(ValueError, match="stale_goal_instance"):
        server.tools["request_peer"](
            "reviewer",
            "stale-review",
            _brief("Do not create work in B"),
        )
    result = server.tools["return_result"](
        receipt["request_id"],
        "A completed its bounded review.",
    )
    assert result["status"] == "queued_for_original_conversation"


def test_manager_inbox_cli_reads_and_decides_current_exact_request(
    tmp_path: Path,
) -> None:
    registry = _create_source_registry(tmp_path)
    receipt = request(
        tmp_path,
        registry,
        "delivery",
        "builder",
        "reviewer",
        "cli-review",
        _brief("Review through the CLI"),
    )
    base = [
        sys.executable,
        "-m",
        "loopx.cli",
        "--runtime-root",
        str(tmp_path),
        "--registry",
        str(registry),
        "manager-inbox",
    ]

    read = subprocess.run(
        [
            *base,
            "read",
            "--goal-id",
            "delivery",
            "--agent-id",
            "reviewer",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert read.returncode == 0, (read.stdout, read.stderr)
    assert json.loads(read.stdout)["items"][0]["goal_ref"] == {
        "goal_id": "delivery",
        "goal_instance_id": INSTANCE_A,
    }

    decision = subprocess.run(
        [
            *base,
            "acknowledge",
            "--goal-id",
            "delivery",
            "--agent-id",
            "reviewer",
            "--request-id",
            receipt["request_id"],
            "--decision",
            "adopt",
            "--reason",
            "Review the exact request.",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert decision.returncode == 0, (decision.stdout, decision.stderr)
    assert json.loads(decision.stdout)["goal_ref"]["goal_instance_id"] == INSTANCE_A


def test_legacy_delivery_keeps_v1_paths_ids_and_json_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.capabilities.manager_context.roundtrip as roundtrip
    import loopx.capabilities.manager_context.tracking as tracking

    fixed_time = "2026-09-26T00:00:00+00:00"
    monkeypatch.setattr(tracking, "_now", lambda: fixed_time)
    monkeypatch.setattr(roundtrip, "_now", lambda: fixed_time)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "delivery",
                        "repo": str(tmp_path),
                        "coordination": {"registered_agents": ["builder"]},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    session = {"session_id": "manager-session", "channel_id": "manager"}
    turn = {
        "client_turn_id": "request-one",
        "origin": "web",
        "message": "Check the plan.",
    }
    target = {"goal_id": "delivery", "agent_id": "builder"}
    source_id = "web:" + _hash(
        [session["session_id"], turn["client_turn_id"]]
    )
    request_id = _hash([source_id, target])

    receipt = deliver(
        tmp_path,
        registry,
        session=session,
        turn=turn,
        request=target,
    )

    assert receipt["request_id"] == request_id
    assert "goal_ref" not in receipt
    entry = {
        "schema_version": ENTRY_SCHEMA,
        "request_id": request_id,
        **target,
        "source_id": source_id,
        "message": turn["message"],
        "instruction": INSTRUCTION,
        "delivered_at": fixed_time,
        "source_channel": "manager",
    }
    route = {
        "request_id": request_id,
        **target,
        "source_id": source_id,
        "session_id": session["session_id"],
        "client_turn_id": turn["client_turn_id"],
        "channel_id": session["channel_id"],
        "registered_at": fixed_time,
    }
    entry_path = (
        _root(tmp_path)
        / "entries"
        / _hash(target)
        / f"{request_id}.json"
    )
    route_path = _root(tmp_path) / "roundtrips" / f"{request_id}.json"
    assert entry_path.read_bytes() == json.dumps(
        entry,
        ensure_ascii=False,
    ).encode()
    assert route_path.read_bytes() == json.dumps(
        route,
        ensure_ascii=False,
    ).encode()


@pytest.mark.parametrize("channel", ["manager", "goal.delivery"])
@pytest.mark.parametrize("recreated", [False, True])
def test_app_snapshot_retains_exact_receiver_disposition(tmp_path, recreated, channel):
    registry = _create_source_registry(tmp_path)
    store, session, receipt = _manager_request(tmp_path, registry, channel=channel)
    read_inbox(tmp_path, registry, "delivery", "builder")
    acknowledge(
        tmp_path, "delivery", "builder", receipt["request_id"], "defer",
        "Waiting for the requested public source.",
        registry=registry, caller_goal_ref=receipt["goal_ref"],
    )
    if recreated:
        _recreate(registry)
    # Exercise the production HTTP snapshot route, reloading the real file store.
    # No model, external message or active Goal is involved.
    snapshot = _http_snapshot(tmp_path, registry, session["session_id"])
    cards = [m["collaboration"] for m in snapshot["messages"] if m.get("collaboration")]
    assert len(cards) == 1
    assert cards[0]["request_id"] == receipt["request_id"]
    assert cards[0]["read_status"] == "supplied"
    assert cards[0]["decision"] == "defer"
    assert cards[0]["decision_reason"] == "Waiting for the requested public source."


@pytest.mark.parametrize("damage", ["route_instance", "receipt_instance", "registry_missing"])
def test_app_readback_never_substitutes_a_different_instance(tmp_path, damage):
    from loopx.capabilities.manager_context.roundtrip import project_chat_session_snapshot

    registry = _create_source_registry(tmp_path)
    store, session, receipt = _manager_request(tmp_path, registry)
    if damage == "route_instance":
        route_path = _root(tmp_path) / "roundtrips" / (receipt["request_id"] + ".json")
        route = json.loads(route_path.read_text())
        route["goal_ref"]["goal_instance_id"] = INSTANCE_B
        _write(route_path, route)
    elif damage == "receipt_instance":
        turn = store.turn_for_client(session["session_id"], "owner-request")
        response = turn["response"]
        response["context_handoff_receipt"]["goal_ref"]["goal_instance_id"] = INSTANCE_B
        store.update_turn(session["session_id"], turn["turn_id"], response=response)
    else:
        registry = tmp_path / "missing-registry.json"
    before = store.messages(session["session_id"])
    snapshot = project_chat_session_snapshot(
        tmp_path, store, session["session_id"], registry=registry,
    )
    assert snapshot["messages"] == before
    assert not any(row.get("collaboration") for row in snapshot["messages"])


@pytest.mark.parametrize("status", ["failed", "timed_out", "interrupted", "completed"])
@pytest.mark.parametrize("channel", ["manager", "goal.delivery"])
@pytest.mark.parametrize("exact", [False, True])
def test_committed_handoff_returns_after_lost_originating_response(tmp_path, status, channel, exact):
    """Losing the caller's response must not lose already delegated work."""
    if exact:
        registry = _create_source_registry(tmp_path)
    else:
        registry = tmp_path / "registry.json"
        registry.write_text(json.dumps({"goals": _source_payload(tmp_path, INSTANCE_A)["goals"]}))
    store, session, receipt = _manager_request(tmp_path, registry, channel=channel, complete=False)
    turn = store.turn_for_client(session["session_id"], "owner-request")
    # Simulate a caller failure after Inbox/route commit, before its handoff
    # receipt is saved. Only disposable synthetic state is fault-injected.
    store.update_turn(session["session_id"], turn["turn_id"], status=status, response=None)
    store.append_message(
        session["session_id"], role="agent", text="Caller response unavailable.",
        turn_id=turn["turn_id"], origin="runtime",
    )
    original = store.load_turn(session["session_id"], turn["turn_id"])
    acknowledge(
        tmp_path, "delivery", "builder", receipt["request_id"], "adopt", "Checking the public input.",
        registry=registry, caller_goal_ref=receipt.get("goal_ref"),
    )
    report(
        tmp_path, "delivery", "builder", receipt["request_id"], "conclusion", "Public input checked.",
        registry=registry, caller_goal_ref=receipt.get("goal_ref"),
    )
    # Reopen the real store, as the production return service does on restart.
    restarted = ChatSessionStore(tmp_path)
    assert drain(tmp_path, registry, restarted, None) == 1
    assert drain(tmp_path, registry, restarted, None) == 0
    assert restarted.load_turn(session["session_id"], turn["turn_id"]) == original
    returns = [m for m in restarted.messages(session["session_id"]) if m.get("origin") == "manager_followup"]
    assert len(returns) == 1
    assert "Public input checked." in returns[0]["text"]
    snapshot = _http_snapshot(tmp_path, registry, session["session_id"])
    returned = [m for m in snapshot["messages"] if m.get("origin") == "manager_followup"]
    assert len(returned) == 1
    assert returned[0]["return_delivery"]["status"] == "delivered"
    assert len([m for m in snapshot["messages"] if m["role"] == "user"]) == 1


@pytest.mark.parametrize("exact", [False, True])
def test_committed_result_waits_for_active_caller_then_returns(tmp_path, exact):
    registry = (_create_source_registry(tmp_path) if exact else tmp_path / "registry.json")
    if not exact:
        registry.write_text(json.dumps({"goals": _source_payload(tmp_path, INSTANCE_A)["goals"]}))
    store, session, receipt = _manager_request(tmp_path, registry, complete=False)
    turn = store.turn_for_client(session["session_id"], "owner-request")
    store.update_turn(session["session_id"], turn["turn_id"], status="running")
    acknowledge(
        tmp_path, "delivery", "builder", receipt["request_id"], "adopt", "Checking the public input.",
        registry=registry, caller_goal_ref=receipt.get("goal_ref"),
    )
    report(
        tmp_path, "delivery", "builder", receipt["request_id"], "conclusion", "Public input checked.",
        registry=registry, caller_goal_ref=receipt.get("goal_ref"),
    )
    now = datetime.now(timezone.utc)
    drain(tmp_path, registry, store, None, now=now)
    assert not any(m.get("origin") == "manager_followup" for m in store.messages(session["session_id"]))
    store.update_turn(session["session_id"], turn["turn_id"], status="failed", response=None)
    # The legacy return pump retains its existing transport backoff.
    later = now + timedelta(minutes=6)
    assert drain(tmp_path, registry, ChatSessionStore(tmp_path), None, now=later) == 1
    assert drain(tmp_path, registry, store, None, now=later) == 0
    assert len([m for m in store.messages(session["session_id"]) if m.get("origin") == "manager_followup"]) == 1


@pytest.mark.parametrize("damage", ["running", "completing", "receipt", "entry", "route"])
def test_lost_response_recovery_requires_the_same_committed_request(tmp_path, damage):
    registry = _create_source_registry(tmp_path)
    store, session, receipt = _external_manager_request(tmp_path, registry)
    turn = store.turn_for_client(session["session_id"], "owner-request")
    store.update_turn(session["session_id"], turn["turn_id"], status="failed", response=None)
    if damage in {"running", "completing"}:
        store.update_turn(session["session_id"], turn["turn_id"], status=damage)
    elif damage == "receipt":
        store.update_turn(session["session_id"], turn["turn_id"], response={
            "context_handoff_receipt": {**receipt, "goal_ref": {**receipt["goal_ref"], "goal_instance_id": INSTANCE_B}},
        })
    elif damage == "entry":
        for path in (_root(tmp_path) / "entries").glob(f"*/{receipt['request_id']}.json"):
            path.unlink()
    else:
        route_path = _root(tmp_path) / "roundtrips" / f"{receipt['request_id']}.json"
        route = json.loads(route_path.read_text())
        _write(route_path, {**route, "source_id": "lark:another-request"})
    calls = []
    assert drain(tmp_path, registry, store, lambda *args: calls.append(args)) == 0
    assert calls == []
    assert not any(m.get("origin") == "manager_followup" for m in store.messages(session["session_id"]))


@pytest.mark.parametrize("revocation", [
    "none", "selected_empty", "blocked_target", "sender_removed",
])
def test_failed_external_turn_returns_only_through_its_current_sender_grant(tmp_path, revocation):
    registry = _create_source_registry(tmp_path)
    store, session, receipt = _external_manager_request(tmp_path, registry)
    turn = store.turn_for_client(session["session_id"], "owner-request")
    store.update_turn(session["session_id"], turn["turn_id"], status="timed_out", response=None)
    policy_path = _root(tmp_path) / "policy.json"
    original_policy = policy_path.read_text()
    policy = json.loads(original_policy)
    source = policy["sources"][session["channel_id"]]
    # Empty targets retain access under the default all_registered scope.
    # Revocation must change an actual grant, not just its optional target list.
    source["targets"] = []
    if revocation == "selected_empty":
        source["local_delivery_scope"] = "selected"
    elif revocation == "blocked_target":
        source["blocked_targets"] = [{"goal_id": "delivery", "agent_id": "builder"}]
    elif revocation == "sender_removed":
        source["sender_ids"] = []
    _write(policy_path, policy)
    revoke = revocation != "none"
    calls = []

    def sender(route, current_session, current_turn, text):
        calls.append((route, current_session, current_turn, text))
        return {"reply_verified": True, "provider_receipt": "sha256:" + "a" * 64}

    assert drain(tmp_path, registry, ChatSessionStore(tmp_path), sender) == (0 if revoke else 1)
    assert len(calls) == (0 if revoke else 1)
    if revoke:
        policy_path.write_text(original_policy)
        assert drain(tmp_path, registry, ChatSessionStore(tmp_path), sender) == 1
        assert len(calls) == 1
    if calls:
        route, current_session, current_turn, text = calls[0]
        assert route["source_id"] == "lark:source"
        assert current_session["session_id"] == session["session_id"]
        assert current_turn["turn_id"] == turn["turn_id"]
        assert "A completed its bounded review." in text
        assert drain(tmp_path, registry, store, sender) == 0


@pytest.mark.parametrize("channel", ["manager", "goal.delivery"])
@pytest.mark.parametrize("exact", [False, True], ids=["legacy", "exact"])
@pytest.mark.parametrize("status", ["running", "failed"])
def test_committed_request_remains_visible_without_a_saved_answer(tmp_path, channel, exact, status):
    registry = _create_source_registry(tmp_path)
    if not exact:
        registry.write_text(json.dumps({"goals": _source_payload(tmp_path, INSTANCE_A)["goals"]}))
    store, session, receipt = _manager_request(tmp_path, registry, channel=channel, complete=False)
    turn = store.turn_for_client(session["session_id"], "owner-request")
    store.update_turn(session["session_id"], turn["turn_id"], status=status, response=None)
    read_inbox(tmp_path, registry, "delivery", "builder")
    before = store.messages(session["session_id"])
    for _ in range(2):
        snapshot = _http_snapshot(tmp_path, registry, session["session_id"])
        cards = [m for m in snapshot["messages"] if m.get("collaboration")]
        assert len(cards) == 1
        assert cards[0]["role"] == "user"
        assert cards[0]["collaboration"]["request_id"] == receipt["request_id"]
        assert cards[0]["collaboration"]["read_status"] == "supplied"
        assert cards[0]["collaboration"]["decision"] == "pending"
        assert cards[0]["collaboration"]["returns"] == []
        assert store.messages(session["session_id"]) == before
    assert store.load_turn(session["session_id"], turn["turn_id"])["status"] == status


@pytest.mark.parametrize("damage", ["other_session", "other_client", "conflicting_receipt", "ambiguous_route", "missing_entry"])
def test_lost_answer_readback_cannot_invent_or_rebind_a_commitment(tmp_path, damage):
    from loopx.capabilities.manager_context.roundtrip import project_chat_session_snapshot
    registry = _create_source_registry(tmp_path)
    store, session, receipt = _manager_request(tmp_path, registry, complete=False)
    turn = store.turn_for_client(session["session_id"], "owner-request")
    store.update_turn(session["session_id"], turn["turn_id"], status="failed", response=None)
    route_path = _root(tmp_path) / "roundtrips" / (receipt["request_id"] + ".json")
    route = json.loads(route_path.read_text())
    if damage == "other_session":
        route["session_id"] = "another-conversation"
        _write(route_path, route)
    elif damage == "other_client":
        route["client_turn_id"] = "another-question"
        _write(route_path, route)
    elif damage == "ambiguous_route":
        _write(route_path.with_name("b" * 64 + ".json"), route)
    elif damage == "missing_entry":
        next((_root(tmp_path) / "entries").glob("*/" + receipt["request_id"] + ".json")).unlink()
    else:
        store.update_turn(session["session_id"], turn["turn_id"], response={"context_handoff_receipt": {**receipt, "agent_id": "other"}})
    before = store.messages(session["session_id"])
    snapshot = project_chat_session_snapshot(tmp_path, store, session["session_id"], registry=registry)
    assert snapshot["messages"] == before
    assert not any(m.get("collaboration") for m in snapshot["messages"])
    assert _http_snapshot(tmp_path, registry, session["session_id"])["messages"] == before


@pytest.mark.parametrize("exact", [False, True], ids=["legacy", "exact"])
def test_lost_answer_recovers_distinct_recipients_around_an_ambiguous_request(tmp_path, exact):
    registry = _create_source_registry(tmp_path)
    if not exact:
        registry.write_text(json.dumps({"goals": _source_payload(tmp_path, INSTANCE_A)["goals"]}))
    store, session, receipt = _manager_request(tmp_path, registry, complete=False)
    turn = store.turn_for_client(session["session_id"], "owner-request")
    other = deliver(tmp_path, registry, session=session, turn=turn,
                    request={"goal_id": "delivery", "agent_id": "reviewer",
                             "brief": _brief("Independently review the delivery plan")})
    store.update_turn(session["session_id"], turn["turn_id"], status="failed", response=None)
    messages = store.messages(session["session_id"])

    def source_bytes():
        return {path.relative_to(_root(tmp_path)): path.read_bytes()
                for path in _root(tmp_path).rglob("*.json")}

    def read_requests():
        before = source_bytes()
        snapshot = _http_snapshot(tmp_path, registry, session["session_id"])
        assert store.messages(session["session_id"]) == messages
        assert source_bytes() == before
        assert store.load_turn(session["session_id"], turn["turn_id"])["response"] is None
        cards = [message for message in snapshot["messages"] if message.get("collaborations")]
        assert len(cards) == 1 and cards[0]["role"] == "user"
        return {item["request_id"]: item for item in cards[0]["collaborations"]}

    initial = read_requests()
    assert set(initial) == {receipt["request_id"], other["request_id"]}
    assert {item["agent_id"] for item in initial.values()} == {"builder", "reviewer"}
    assert all(item["returns"] == [] for item in initial.values())
    route_path = _root(tmp_path) / "roundtrips" / (receipt["request_id"] + ".json")
    duplicate = route_path.with_name("b" * 64 + ".json")
    _write(duplicate, json.loads(route_path.read_text()))
    for _ in range(2):
        assert read_requests() == {other["request_id"]: initial[other["request_id"]]}
    duplicate.unlink()
    assert read_requests() == initial


def test_exact_instance_updates_keep_original_route_and_http_readback(tmp_path):
    registry = _create_source_registry(tmp_path)
    store, session, receipt = _manager_request(tmp_path, registry)
    rid, goal_ref = receipt["request_id"], receipt["goal_ref"]
    acknowledge(tmp_path, "delivery", "builder", rid, "adopt", "Accepted", registry=registry, caller_goal_ref=goal_ref)
    report(tmp_path, "delivery", "builder", rid, "conclusion", "Waiting for review.", registry=registry, caller_goal_ref=goal_ref)
    assert drain(tmp_path, registry, store, None) == 1
    _recreate(registry)
    update = report(tmp_path, "delivery", "builder", rid, "conclusion", "Review complete.", registry=registry, caller_goal_ref=goal_ref, update_id="review-complete")
    assert drain(tmp_path, registry, ChatSessionStore(tmp_path), None) == 1
    assert drain(tmp_path, registry, ChatSessionStore(tmp_path), None) == 0
    snapshot = _http_snapshot(tmp_path, registry, session["session_id"])
    messages = [m for m in snapshot["messages"] if m.get("origin") == "manager_followup"]
    assert [m["text"].split("\n\n", 1)[0] for m in messages] == ["Waiting for review.", "Review complete."]
    assert messages[-1]["return_delivery"]["result_key"] == update["result_key"]
    assert messages[-1]["return_delivery"]["status"] == "delivered"
    with pytest.raises((ValueError, FileNotFoundError)):
        report(tmp_path, "delivery", "builder", rid, "conclusion", "Wrong generation.", registry=registry, caller_goal_ref={"goal_id": "delivery", "goal_instance_id": INSTANCE_B}, update_id="wrong-instance")


def test_native_return_process_exit_recovers_the_original_attempt(tmp_path):
    from loopx.capabilities.manager_context import target_authority
    from loopx.control_plane.collaboration.source_chat_observation import original_delivery_facts

    registry = _create_source_registry(tmp_path)
    store, session, receipt = _external_manager_request(tmp_path, registry)
    rid = receipt["request_id"]
    folder = _root(tmp_path)
    entry_path = folder / "entries" / _hash({"goal_ref": receipt["goal_ref"], "agent_id": "builder"}) / (rid + ".json")
    entry = json.loads(entry_path.read_text())
    route = json.loads((folder / "roundtrips" / (rid + ".json")).read_text())
    turn = store.turn_for_client(session["session_id"], "owner-request")
    grant = target_authority(tmp_path, session=session, turn=turn,
                             target={"goal_id": "delivery", "agent_id": "builder"})
    command = {
        "schema_version": "manager_return_delivery_transaction_v0", "runtime_root": str(tmp_path),
        "request_id": rid, "result_key": "conclusion", "exact": True,
        "now": "2026-01-02T03:04:05.123456+00:00",
        "facts": {"entry": entry, "entry_path": str(entry_path), "route": route,
                  "session": session, "turn": turn, "grant": grant,
                  "scope": {"profile_id": "source_session_v1", "caller_goal_ref": receipt["goal_ref"],
                            "current_goal_ref": receipt["goal_ref"]},
                  "initial_delivery": original_delivery_facts(entry, route, turn, source_id=grant["source_id"])},
    }
    module = (Path(__file__).parents[1] / "loopx/control_plane/collaboration/return_delivery.ts").as_uri()

    def invoke(phase, *, crash=False, **payload):
        script = (f"import {{transactManagerReturnDelivery}} from {json.dumps(module)};"
                  "const result=await transactManagerReturnDelivery(JSON.parse(process.argv[1]));"
                  + ("process.exit(17);" if crash else "process.stdout.write(JSON.stringify(result));"))
        child = subprocess.run(["node", "--no-warnings", "--experimental-strip-types", "--input-type=module",
                                "-e", script, json.dumps({**command, **payload, "phase": phase})],
                               capture_output=True, text=True, encoding="utf-8", timeout=10)
        assert child.returncode == (17 if crash else 0), child.stderr
        return None if crash else json.loads(child.stdout)

    plan = invoke("prepare")
    assert plan["action"] == "send"
    attempt = {"schema_version": "manager_return_delivery_attempt_v0", "provider": "fixture",
               "message_ref": "om_original", "intent_digest": "sha256:" + "a" * 64,
               "provider_receipt": "sha256:" + "b" * 64}
    invoke("attempt", crash=True, **{**plan, "attempt": attempt})
    resumed = invoke("prepare", now="2026-01-02T03:06:05.123456+00:00")
    assert resumed["action"] == "verify" and resumed["attempt"] == attempt
    invoke("settle", **resumed, now="2026-01-02T03:06:05.123456+00:00",
           outcome={"kind": "verified", "verification": {"verification_performed": True, "reply_verified": True}})
    state_path = folder / "replies" / rid / "conclusion.delivery.json"
    state = json.loads(state_path.read_text())
    assert state["status"] == "delivered" and state["goal_ref"] == receipt["goal_ref"]
    assert state["provider_receipt"] == attempt["provider_receipt"]
    assert invoke("prepare")["action"] == "skip"
    assert json.loads(state_path.read_text()) == state


@pytest.mark.parametrize("exact", [False, True], ids=["legacy", "exact"])
@pytest.mark.parametrize("start_offset", [0, 1], ids=["earlier-local-clock", "later-local-clock"])
def test_return_retry_clock_keeps_the_original_chat(tmp_path, monkeypatch, exact, start_offset):
    registry = _create_source_registry(tmp_path)
    if not exact:
        registry.write_text(json.dumps({"goals": _source_payload(tmp_path, INSTANCE_A)["goals"]}))
    store, session, receipt = _manager_request(tmp_path, registry)
    rid, goal_ref = receipt["request_id"], receipt.get("goal_ref")
    acknowledge(tmp_path, "delivery", "builder", rid, "adopt", "Accepted", registry=registry, caller_goal_ref=goal_ref)
    report(tmp_path, "delivery", "builder", rid, "conclusion", "Verified delivery findings.",
           registry=registry, caller_goal_ref=goal_ref)
    started = datetime(2026, 1, 2, 3 + start_offset, tzinfo=timezone(timedelta(hours=start_offset)))
    caller_zone = timezone(timedelta(hours=1 - start_offset))
    state_path = _root(tmp_path) / "replies" / rid / "conclusion.delivery.json"
    route_path = _root(tmp_path) / "roundtrips" / (rid + ".json")
    original_route = route_path.read_bytes()
    original_turn = store.turn_for_client(session["session_id"], "owner-request")
    original_messages = store.messages(session["session_id"])

    def unavailable_chat(*_args, **_kwargs):
        raise OSError("chat write temporarily unavailable")

    with monkeypatch.context() as temporary:
        temporary.setattr(store, "append_message", unavailable_chat)
        assert drain(tmp_path, registry, store, None, now=started) == 1
    state = json.loads(state_path.read_text())
    deadline = started + timedelta(seconds=10)
    assert state["status"] == "retry_pending"
    assert state["retry_at"] == deadline.isoformat()
    before = state_path.read_bytes()
    assert drain(tmp_path, registry, store, None,
                 now=(deadline - timedelta(microseconds=1)).astimezone(caller_zone)) == 0
    assert state_path.read_bytes() == before
    assert store.messages(session["session_id"]) == original_messages
    recover = """from datetime import datetime
from pathlib import Path
import sys
from loopx.chat_store import ChatSessionStore
from loopx.capabilities.manager_context.roundtrip import drain
root = Path(sys.argv[1])
print(drain(root, Path(sys.argv[2]), ChatSessionStore(root), None,
            now=datetime.fromisoformat(sys.argv[3])))
"""
    child = subprocess.run([sys.executable, "-c", recover, str(tmp_path), str(registry),
                            deadline.astimezone(caller_zone).isoformat()],
                           cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=30)
    assert child.returncode == 0, child.stderr
    assert child.stdout.strip() == "1", child.stderr
    snapshot = _http_snapshot(tmp_path, registry, session["session_id"])
    returned = [m for m in snapshot["messages"] if m.get("origin") == "manager_followup"]
    assert len(returned) == 1
    assert returned[0]["text"].split("\n\n", 1)[0] == "Verified delivery findings."
    assert returned[0]["return_delivery"]["status"] == "delivered"
    assert route_path.read_bytes() == original_route
    current_turn = store.load_turn(session["session_id"], original_turn["turn_id"])
    assert current_turn["response"] == original_turn["response"]
    assert current_turn["status"] == original_turn["status"]
    saved, messages = state_path.read_bytes(), store.messages(session["session_id"])
    assert drain(tmp_path, registry, ChatSessionStore(tmp_path), None,
                 now=(deadline + timedelta(seconds=1)).astimezone(caller_zone)) == 0
    assert state_path.read_bytes() == saved
    assert store.messages(session["session_id"]) == messages


def test_collaboration_goal_scope_and_lifecycle_enter_effect_runtime_request_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.collaboration import goal_instance_scope as scope_mod

    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "delivery",
                        "repo": str(tmp_path),
                        "status": "active",
                        "coordination": {"registered_agents": ["builder", "reviewer"]},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    seen: list[object] = []

    def _fake_decide(op: str, _req: dict) -> dict:
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        if op == "collaboration.goal_instance.inspect_original_requests":
            return {"items": [{"kind": "legacy"}]}
        return {"kind": "legacy"}

    monkeypatch.setattr(scope_mod, "effect_runtime_result", _fake_decide)

    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    with scope_mod.collaboration_goal_scope(
        registry, goal_id="delivery", agents=("builder", "reviewer"),
    ) as scope:
        outer_rev = effect_runtime._REQUEST_RUNTIME_REVISION.get()
        assert outer_rev is not None
        assert scope_mod.decide_collaboration_lifecycle(
            scope, operation="original_request_inspect",
        ) == {"kind": "legacy"}
        assert scope_mod.inspect_original_request_batch(
            scope, [{"request": {}, "route": {}}],
        ) == [{"kind": "legacy"}]
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert seen == [outer_rev, outer_rev]

    seen.clear()
    standalone_scope = scope_mod.CollaborationGoalScope(
        registry_path=registry,
        goal_id="delivery",
        goal={"id": "delivery"},
        profile_id=None,
        caller_goal_ref=None,
        current_goal_ref=None,
    )
    assert scope_mod.decide_collaboration_lifecycle(
        standalone_scope, operation="original_request_inspect",
    ) == {"kind": "legacy"}
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert scope_mod.inspect_original_request_batch(
        standalone_scope, [{"request": {}, "route": {}}],
    ) == [{"kind": "legacy"}]
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert len(seen) == 2 and all(rev is not None for rev in seen) and seen[0] is not seen[1]

"""Semantic delegation, two review rounds and recovery over the real CLI/store."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from loopx.cli import main as cli_main

from loopx.capabilities.manager_context import (
    POLICY_SCHEMA,
    _root,
    _write,
    deliver,
    pending,
    normalize_request,
    register_ingress,
    turn_start_hook,
)
from loopx.control_plane.collaboration.peers import (
    request,
    returns,
    consume_return,
    input_readiness,
    read_inbox,
)
from loopx.capabilities.manager_context.roundtrip import (
    drain,
    project_chat_session_snapshot,
)
from loopx.capabilities.manager_context.tracking import query
from loopx.chat_store import ChatSessionStore


@pytest.mark.parametrize("raw_path", [
    r"\\?\D:\Peer inbox #1%\messages.sqlite3",
    r"\\?\UNC\server\share\Peer inbox #1%\messages.sqlite3",
    r"\\server\share\Peer inbox #1%\messages.sqlite3",
])
def test_peer_mailbox_uri_preserves_windows_native_paths(raw_path, monkeypatch, tmp_path):
    import sqlite3
    from pathlib import PureWindowsPath
    from types import SimpleNamespace
    from urllib.parse import unquote_to_bytes, urlsplit

    from loopx.control_plane.collaboration import peer_mailbox

    path = PureWindowsPath(raw_path)
    database = tmp_path / peer_mailbox.DATABASE
    native_database = SimpleNamespace(absolute=lambda: path, parents=database.parents, parts=database.parts)
    connect = sqlite3.connect
    addresses = []

    def open_local(address, *, uri, **options):
        assert uri
        addresses.append(address)
        return connect(":memory:", **options)

    monkeypatch.setattr(peer_mailbox.sqlite3, "connect", open_local)
    with peer_mailbox._connection(native_database, write=True):
        pass

    address, = addresses
    uri = urlsplit(address)
    assert (uri.scheme, uri.netloc, uri.query) == ("file", "", "mode=rw")
    assert unquote_to_bytes(uri.path) == os.fsencode(path)
    assert (tmp_path / peer_mailbox.PROVISIONED).is_file()


def test_peer_mailbox_reopen_preserves_mode_and_address(tmp_path):
    import sqlite3
    from loopx.control_plane.collaboration import peer_mailbox
    from loopx.control_plane.runtime.file_paths import windows_extended_path

    root = windows_extended_path(tmp_path / ("a" * 108) / ("b" * 108) / "peer #1%")
    database = root / peer_mailbox.DATABASE
    database.parent.mkdir(parents=True)
    with pytest.raises(OSError, match="peer mailbox transaction failed"):
        with peer_mailbox._connection(database, write=True):
            pytest.fail("reopening a missing mailbox must fail")
    assert not database.exists()
    database.parent.rmdir()
    assert peer_mailbox._database(root, create=True) == database
    with peer_mailbox._connection(database, write=True) as connection:
        connection.execute("CREATE TABLE example (value TEXT)")
        connection.execute("INSERT INTO example VALUES ('original')")
    with peer_mailbox._connection(database) as connection:
        assert connection.execute("SELECT value FROM example").fetchone() == ("original",)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("DELETE FROM example")


@pytest.fixture
def scenario(tmp_path):
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "delivery",
                        "repo": str(tmp_path),
                        "coordination": {
                            "registered_agents": ["builder", "reviewer", "analyst"]
                        },
                    }
                ]
            }
        )
    )
    (tmp_path / "inputs").mkdir()
    artifact = tmp_path / "inputs" / "demand.csv"
    artifact.write_text("sku,demand\na,15\nb,0\n")
    brief = {
        "schema_version": "collaboration_brief_v0",
        "purpose": "Produce a stock plan",
        "context": "The owner rejected using an average. Latest correction: reserve two units.",
        "constraints": ["No external orders", "Never allocate negative quantities"],
        "inputs": [
            {
                "ref": "inputs/demand.csv",
                "description": "Demand fixture",
                "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
            }
        ],
        "acceptance": [
            "Total allocation is within available stock",
            "Zero-demand items receive zero",
        ],
        "return_requirement": "Return the plan and independent review findings, including unresolved gaps.",
    }
    store = ChatSessionStore(tmp_path)
    session = store.create_session(
        goal_id="loopx-manager",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="fixture",
        channel_id="manager",
    )
    turn, _ = store.create_turn(
        session["session_id"],
        client_turn_id="owner-correction",
        message="Use the correction above and have a peer check it.",
        origin="web",
    )
    receipt = deliver(
        tmp_path,
        registry,
        session=session,
        turn=turn,
        request={"goal_id": "delivery", "agent_id": "builder", "brief": brief},
    )
    store.update_turn(
        session["session_id"],
        turn["turn_id"],
        status="completing",
        response={"message": "Delegated", "context_handoff_receipt": receipt},
    )
    store.finalize_managed_turn_completion(session["session_id"], turn["turn_id"])
    return tmp_path, registry, brief, store, session, turn, receipt["request_id"]


def cli(root, registry, agent, action, *args, ok=True, via_subprocess=False):
    argv = [
        "--runtime-root",
        str(root),
        "--registry",
        str(registry),
        "manager-inbox",
        action,
        "--goal-id",
        "delivery",
        "--agent-id",
        agent,
        *(str(arg) for arg in args),
    ]
    if via_subprocess:
        proc = subprocess.run(
            [sys.executable, "-m", "loopx.cli", *argv],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            cwd=registry.parent,
        )
        result = json.loads(proc.stdout)
        assert proc.returncode == (0 if ok else 1), (proc.stdout, proc.stderr)
        return result
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    prev_cwd = os.getcwd()
    try:
        os.chdir(registry.parent)
        with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
            try:
                code = cli_main(argv)
            except SystemExit as exc:
                if exc.code is None:
                    code = 0
                elif isinstance(exc.code, int):
                    code = exc.code
                else:
                    stderr_buf.write(str(exc.code))
                    code = 1
    finally:
        os.chdir(prev_cwd)
    result = json.loads(stdout_buf.getvalue())
    assert code == (0 if ok else 1), (stdout_buf.getvalue(), stderr_buf.getvalue())
    return result


def test_peer_cli_preserves_unicode_request_and_reply(scenario):
    root, registry, brief, _, _, _, parent = scenario
    purpose = "独立复核恢复计划 🚀"
    reply = "已验证库存约束，恢复完成 🚀"
    path = root / "unicode-peer-brief.json"
    path.write_text(json.dumps({**brief, "purpose": purpose}, ensure_ascii=False), encoding="utf-8")
    request_id = cli(root, registry, "builder", "request", "--peer-agent-id", "reviewer",
                     "--operation-id", "unicode-review", "--brief-file", str(path),
                     "--parent-request-id", parent, via_subprocess=True)["request_id"]
    received = next(item for item in cli(root, registry, "reviewer", "read", via_subprocess=True)["items"]
                    if item["request_id"] == request_id)
    assert received["brief"]["purpose"] == purpose
    cli(root, registry, "reviewer", "acknowledge", "--request-id", request_id,
        "--decision", "adopt", "--reason", "按原约束进行独立复核。")
    cli(root, registry, "reviewer", "report", "--request-id", request_id, "--reply-text", reply, via_subprocess=True)
    returned = cli(
        root,
        registry,
        "builder",
        "read",
        "--turn-instance-id",
        "turn-unicode",
        via_subprocess=True,
    )["peer_returns"]["items"][0]
    assert (
        returned["request_id"] == request_id
        and returned["text"] == reply
        and returned["parent_request_id"] == parent
    )
    assert "acknowledge_command" not in returned
    delivery = _root(root) / "replies" / request_id / "conclusion.delivery.json"
    transport_receipt = json.loads(delivery.read_text())
    assert transport_receipt["status"] == "delivered" and "model_turn" not in transport_receipt
    for disposition in ("accepted", "deferred", "rejected"):
        refused = cli(root, registry, "builder", "acknowledge-return", "--request-id", request_id,
            "--turn-instance-id", "turn-unicode", "--disposition", disposition, ok=False)
        assert "in this work Turn" in refused["error"]
    hook = turn_start_hook(root, registry, "delivery", "builder")
    assert hook.producer()["agent_read_required"]
    assert hook.context_reader()["unfinished_delegations"]["return_attention"]["count"] == 1
    assert json.loads(delivery.read_text()) == transport_receipt
    rejected = cli(root, registry, "unknown-agent", "read", ok=False)
    assert rejected["ok"] is False and "recipient is not registered" in rejected["error"]


@pytest.fixture
def external_scenario(scenario):
    root, registry, brief, store, _, _, _ = scenario
    session = store.create_session(
        goal_id="loopx-manager", agent_id="codex", adapter_kind="codex_app_server",
        upstream_thread_id="external-fixture", channel_id="manager.external.fixture",
    )
    turn, _ = store.create_turn(
        session["session_id"], client_turn_id="external-request",
        message="Have the stock-plan owner handle this and ask for an independent check.",
        origin="lark",
    )
    policy_path = _root(root) / "policy.json"
    _write(policy_path, {
        "schema_version": POLICY_SCHEMA,
        "sources": {session["channel_id"]: {
            "local_delivery_scope": "selected", "sender_ids": ["fixture-owner"],
            "targets": [{"goal_id": "delivery", "agent_id": agent}
                        for agent in ("builder", "reviewer")],
        }},
    })
    register_ingress(
        root, session_id=session["session_id"], client_turn_id=turn["client_turn_id"],
        channel=session["channel_id"], sender_id="fixture-owner",
        message=turn["message"], source_id="lark:fixture-request",
    )
    receipt = deliver(root, registry, session=session, turn=turn,
                      request={"goal_id": "delivery", "agent_id": "builder", "brief": brief})
    store.update_turn(session["session_id"], turn["turn_id"], status="completing",
                      response={"message": "Delivered", "context_handoff_receipt": receipt})
    store.finalize_managed_turn_completion(session["session_id"], turn["turn_id"])
    return root, registry, brief, store, session, turn, receipt["request_id"]


@pytest.mark.parametrize("scope", ["selected_agent", "selected_goal", "all_registered"])
def test_granted_external_peer_request_returns_through_original_conversation(external_scenario, scope):
    root, registry, brief, store, session, turn, parent = external_scenario
    if scope != "selected_agent":
        policy_path = _root(root) / "policy.json"
        policy = json.loads(policy_path.read_text())
        policy["sources"][session["channel_id"]]["targets"] = [{"goal_id": "delivery"}]
        if scope == "all_registered":
            del policy["sources"][session["channel_id"]]["local_delivery_scope"]
            del policy["sources"][session["channel_id"]]["targets"]
        _write(policy_path, policy)
    path = root / "external-review.json"
    path.write_text(json.dumps(brief))
    args = ("--peer-agent-id", "reviewer", "--operation-id", "external-review",
            "--brief-file", str(path), "--parent-request-id", parent)
    first = cli(root, registry, "builder", "request", *args)
    assert not first["todo_created"] and not first["execution_interrupted"]
    assert cli(root, registry, "builder", "request", *args)["replayed"]
    rid = first["request_id"]
    received = next(item for item in cli(root, registry, "reviewer", "read")["items"]
                    if item["request_id"] == rid)
    assert received["inherited_context"]["message"] == turn["message"]
    cli(root, registry, "reviewer", "acknowledge", "--request-id", rid,
        "--decision", "adopt", "--reason", "Will check the corrected stock plan.")
    cli(root, registry, "reviewer", "report", "--request-id", rid,
        "--reply-text", "Checked the stock constraint and zero-demand item; both pass.")
    returned = read_inbox(root, registry, "delivery", "builder",
        turn_instance_id="turn-external")["peer_returns"]["items"][0]
    assert returned["parent_request_id"] == parent
    cli(root, registry, "builder", "acknowledge-return", "--request-id", rid,
        "--turn-instance-id", "turn-external", "--disposition", "accepted")
    cli(root, registry, "builder", "acknowledge", "--request-id", parent,
        "--decision", "adopt", "--reason", "Incorporated the independent check.")
    cli(root, registry, "builder", "report", "--request-id", parent,
        "--reply-text", "Stock plan delivered with the independent check.")
    sent = []

    def sender(route, source_session, source_turn, text):
        sent.append((route["channel_id"], source_session["session_id"], source_turn["turn_id"], text))
        return {"ok": True, "reply_verified": True}

    for _ in range(2):
        drain(root, registry, ChatSessionStore(root), sender)
    assert len(sent) == 1
    assert sent[0][:3] == (session["channel_id"], session["session_id"], turn["turn_id"])
    body, provenance = sent[0][3].split("\n\n", 1)
    assert body == "Stock plan delivered with the independent check."
    assert provenance == f"协作回复 · builder · 委托 {parent[:8]}"
    assert not query(root, registry, goal_ids=["delivery"], owner_scope=False,
                     channel_id="manager.external.unrelated")["rows"]


@pytest.mark.parametrize("change", [
    "receiver_revoked", "source_agent_revoked", "sender_revoked", "source_changed",
    "route_missing", "route_changed", "session_closed",
])
def test_external_forwarding_rechecks_provenance_before_any_peer_write(external_scenario, change):
    root, registry, brief, store, session, turn, parent = external_scenario
    folder = _root(root)
    if change.endswith("revoked"):
        policy = json.loads((folder / "policy.json").read_text())
        source = policy["sources"][session["channel_id"]]
        if change == "sender_revoked":
            source["sender_ids"] = []
        else:
            agent = "reviewer" if change == "receiver_revoked" else "builder"
            source["targets"] = [item for item in source["targets"] if item["agent_id"] != agent]
        _write(folder / "policy.json", policy)
    elif change == "source_changed":
        path = next((folder / "ingress").glob("*.json"))
        _write(path, {**json.loads(path.read_text()), "source_id": "lark:another-request"})
    elif change.startswith("route_"):
        path = folder / "roundtrips" / (parent + ".json")
        if change == "route_missing":
            path.unlink()
        else:
            _write(path, {**json.loads(path.read_text()), "goal_ref": {"goal_id": "other"}})
    else:
        assert store.close_managed_session(session["session_id"])
    before = {path: path.read_bytes() for path in folder.rglob("*.json")}
    with pytest.raises(ValueError, match="(not authorized|authorization unavailable|conversation unavailable|identity mismatch)"):
        request(root, registry, "delivery", "builder", "reviewer", "forbidden", brief, parent)
    assert {path: path.read_bytes() for path in folder.rglob("*.json")} == before


def test_external_parent_lineage_cannot_launder_a_second_hop(external_scenario):
    root, registry, brief, *_rest, parent = external_scenario
    first = request(root, registry, "delivery", "builder", "reviewer", "first", brief, parent)
    with pytest.raises(ValueError, match="analyst is not authorized"):
        request(root, registry, "delivery", "reviewer", "analyst", "second", brief, first["request_id"])
    policy_path = _root(root) / "policy.json"
    policy = json.loads(policy_path.read_text())
    source = policy["sources"]["manager.external.fixture"]
    source["targets"].append({"goal_id": "delivery", "agent_id": "analyst"})
    _write(policy_path, policy)
    second = request(root, registry, "delivery", "reviewer", "analyst", "second", brief, first["request_id"])
    inherited = pending(root, "delivery", "analyst")["items"][0]["inherited_context"]
    assert inherited["request_id"] == parent
    source["targets"] = [item for item in source["targets"] if item["agent_id"] != "builder"]
    _write(policy_path, policy)
    with pytest.raises(ValueError, match="builder is not authorized"):
        request(root, registry, "delivery", "analyst", "reviewer", "third", brief, second["request_id"])


def test_two_peer_review_rounds_return_to_original_conversation_after_restart(scenario):
    root, registry, brief, store, session, turn, parent = scenario
    builder = cli(root, registry, "builder", "read")["items"][0]
    assert builder["message"] == turn["message"]
    assert builder["brief"] == brief
    assert builder["input_readiness"][0]["status"] == "available"
    cli(
        root,
        registry,
        "builder",
        "acknowledge",
        "--request-id",
        parent,
        "--decision",
        "adopt",
        "--reason",
        "Will use the corrected reserve rule.",
    )
    ids = []
    for number in (1, 2):
        review = {**brief, "purpose": f"Independently review stock plan round {number}"}
        path = root / "review.json"
        path.write_text(json.dumps(review))
        args = (
            "--peer-agent-id",
            "reviewer",
            "--operation-id",
            f"review-{number}",
            "--brief-file",
            str(path),
            "--parent-request-id",
            parent,
        )
        rid = cli(root, registry, "builder", "request", *args)["request_id"]
        ids.append(rid)
        assert cli(root, registry, "builder", "request", *args)["replayed"]
        received = cli(root, registry, "reviewer", "read")["items"][0]
        assert received["inherited_context"]["brief"] == brief
        assert received["source_agent_id"] == "builder"
        cli(
            root,
            registry,
            "reviewer",
            "acknowledge",
            "--request-id",
            rid,
            "--decision",
            "adopt",
            "--reason",
            "Independent artifact check.",
        )
        result_text = (
            "Reserve missing; revise."
            if number == 1
            else "Reserve and zero-demand checks passed."
        )
        cli(
            root,
            registry,
            "reviewer",
            "report",
            "--request-id",
            rid,
            "--reply-text",
            result_text,
        )
        # The Chat pump cannot send a peer reply to any conversation.
        assert drain(root, registry, store, None) == 0
        assert turn_start_hook(root, registry, "delivery", "builder").producer()[
            "agent_read_required"
        ]
        # Both the bound host and new CLI processes reconstruct the original context.
        page = read_inbox(root, registry, "delivery", "builder", turn_instance_id="turn-replay")
        returned = page["peer_returns"]["items"][0]
        assert (
            returned["text"] == result_text and returned["parent_request_id"] == parent
        )
        assert (
            cli(root, registry, "builder", "read")["peer_returns"]["items"][0]
            == {key: value for key, value in returned.items() if key != "acknowledge_command"}
        )
        cli(root, registry, "builder", "acknowledge-return", "--request-id", rid,
            "--turn-instance-id", "turn-replay", "--disposition", "accepted")
        cli(root, registry, "builder", "acknowledge-return", "--request-id", rid,
            "--turn-instance-id", "turn-replay", "--disposition", "accepted")
        assert not returns(root, "delivery", "builder")["items"]
    assert ids[0] != ids[1]
    cli(
        root,
        registry,
        "builder",
        "report",
        "--request-id",
        parent,
        "--reply-text",
        "Revised the reserve after peer review; the second check passed.",
    )
    assert drain(root, registry, ChatSessionStore(root), None) == 1
    assert drain(root, registry, ChatSessionStore(root), None) == 0
    snapshot = project_chat_session_snapshot(root, store, session["session_id"], registry=registry)
    assert sum(m.get("origin") == "manager_followup" for m in snapshot["messages"]) == 1
    card = next(
        m["collaboration"] for m in snapshot["messages"] if m.get("collaboration")
    )
    assert (
        card["brief"] == brief
        and card["decision"] == "adopt"
        and card["read_status"] == "supplied"
    )
    assert card["returns"][-1]["status"] == "delivered"
    assert not pending(root, "delivery", "builder")["items"]


@pytest.mark.parametrize("exact", [False, True], ids=["legacy", "goal-instance"])
@pytest.mark.parametrize("interrupted", [False, True], ids=["delivered", "prepared"])
def test_peer_request_recovers_original_guidance_after_upgrade(scenario, monkeypatch, exact, interrupted):
    from loopx.control_plane.collaboration import peers

    root, registry, brief, *_ = scenario
    if exact:
        from loopx.control_plane.projects.registry_codec import source_session_registry_transaction

        data = json.loads(registry.read_text())
        data["goals"][0]["goal_instance_id"] = "ginst_" + "a" * 32
        data.update(profile_id="source_session_v1", session_bindings=[], session_receipts=[], lifetime_receipts=[])
        registry = root / "exact-source" / "registry.json"
        with source_session_registry_transaction(registry, operation="test_create_exact_source", create=lambda: data) as transaction:
            transaction.commit(transaction.payload_copy())

    def send(value=brief):
        return request(root, registry, "delivery", "builder", "reviewer", "review-upgrade", value)

    original_write = peers._write_file

    def stop_before_entry(path, value):
        if path.parent.parent.name == "entries":
            raise OSError("publication interrupted")
        original_write(path, value)

    with monkeypatch.context() as old_version:
        old_version.setattr(peers, "PEER_INSTRUCTION", "Earlier receiver guidance.")
        if interrupted:
            old_version.setattr(peers, "_write_file", stop_before_entry)
            with pytest.raises(OSError, match="publication interrupted"):
                send()
        else:
            first = send()
    before = {p.relative_to(_root(root)): p.read_bytes() for p in _root(root).rglob("*.json")}

    if interrupted:
        # A fresh receiver sees the committed inbox even before the writer
        # reconstructs its compatibility projection.
        offered = cli(root, registry, "reviewer", "read")["items"]
        assert any(item["instruction"] == "Earlier receiver guidance." for item in offered)
    recovered = send()
    assert recovered["replayed"]
    rid = recovered["request_id"]
    entry = next(_root(root).glob("entries/*/" + rid + ".json"))
    stored_entry = json.loads(entry.read_text())
    if exact:
        assert stored_entry["schema_version"] == "loopx_manager_context_entry_v2"
        assert stored_entry["goal_ref"] == {"goal_id": "delivery", "goal_instance_id": "ginst_" + "a" * 32}
    else:
        assert stored_entry["schema_version"] == "loopx_manager_context_entry_v1"
        assert "goal_ref" not in stored_entry
    assert stored_entry["instruction"] == "Earlier receiver guidance."
    assert all((_root(root) / p).read_bytes() == value for p, value in before.items())
    if not interrupted:
        assert recovered == {**first, "replayed": True}

    cli(root, registry, "reviewer", "acknowledge", "--request-id", rid,
        "--decision", "adopt", "--reason", "Retain the original work")
    cli(root, registry, "reviewer", "report", "--request-id", rid,
        "--reply-text", "Original review result")
    settled = {p.relative_to(_root(root)): p.read_bytes() for p in _root(root).rglob("*.json")}
    assert send() == {**recovered, "replayed": True}
    assert {p.relative_to(_root(root)): p.read_bytes() for p in _root(root).rglob("*.json")} == settled
    with pytest.raises(ValueError, match="identity conflict"):
        send({**brief, "purpose": "A different task"})
    assert {p.relative_to(_root(root)): p.read_bytes() for p in _root(root).rglob("*.json")} == settled


def test_peer_request_rollback_leaves_no_route_or_receiver_entry(scenario, monkeypatch):
    from contextlib import contextmanager
    from loopx.control_plane.collaboration import peer_mailbox

    root, registry, brief, *_ = scenario
    owner = _root(root)
    existing_routes = set((owner / "roundtrips").glob("*.json"))
    connect = peer_mailbox._connection

    @contextmanager
    def interrupt_before_commit(*args, **kwargs):
        with connect(*args, **kwargs) as database:
            yield database
            if kwargs.get("write"):
                raise OSError("publication interrupted before commit")

    with monkeypatch.context() as failed:
        failed.setattr(peer_mailbox, "_connection", interrupt_before_commit)
        with pytest.raises(OSError, match="publication interrupted before commit"):
            request(root, registry, "delivery", "builder", "reviewer", "route-retry", brief)
    assert pending(root, "delivery", "reviewer")["items"] == []
    assert set((owner / "roundtrips").glob("*.json")) == existing_routes

    recovered = request(root, registry, "delivery", "builder", "reviewer", "route-retry", brief)
    rid = recovered["request_id"]
    assert recovered["replayed"] is False
    assert not (owner / "roundtrips" / (rid + ".json")).exists()
    assert [item["request_id"] for item in cli(root, registry, "reviewer", "read")["items"]] == [rid]
    cli(root, registry, "reviewer", "acknowledge", "--request-id", rid,
        "--decision", "adopt", "--reason", "Review the request")
    cli(root, registry, "reviewer", "report", "--request-id", rid, "--reply-text", "Review complete")
    assert [item["request_id"] for item in cli(root, registry, "builder", "read")["peer_returns"]["items"]] == [rid]

    copied_route = owner / "roundtrips" / (rid + ".json")
    canonical = peer_mailbox.return_route(copied_route)
    copied_route.write_text(json.dumps({**canonical, "source_agent_id": "analyst"}))
    with pytest.raises(ValueError, match="peer return route identity conflict"):
        returns(root, "delivery", "builder")
    with pytest.raises(ValueError, match="peer return route identity conflict"):
        consume_return(root, "delivery", "builder", rid, turn_instance_id="turn-route", disposition="accepted")
    copied_route.unlink()
    assert [item["request_id"] for item in cli(root, registry, "builder", "read")["peer_returns"]["items"]] == [rid]


@pytest.mark.parametrize("changed_fields", [
    {"kind": "unknown"},
    {"channel_id": "unknown"},
    {"recipient": None},
])
def test_peer_report_rejects_incompatible_legacy_route(scenario, changed_fields):
    from loopx.control_plane.collaboration import peer_mailbox

    root, registry, brief, *_ = scenario
    published = request(root, registry, "delivery", "builder", "reviewer", "route-shape", brief)
    rid = published["request_id"]
    cli(root, registry, "reviewer", "acknowledge", "--request-id", rid,
        "--decision", "adopt", "--reason", "Review the request")
    owner = _root(root)
    path = owner / "roundtrips" / (rid + ".json")
    canonical = peer_mailbox.return_route(path)
    assert canonical is not None
    path.write_text(json.dumps({**canonical, **changed_fields}))
    failed = cli(root, registry, "reviewer", "report", "--request-id", rid,
        "--reply-text", "Review complete", ok=False)
    assert "peer return route identity conflict" in failed["error"]
    assert peer_mailbox.result_keys(owner / "replies" / rid) == []

    path.unlink()
    result = cli(root, registry, "reviewer", "report", "--request-id", rid, "--reply-text", "Review complete")
    assert result["status"] == "queued_for_requester"
    assert [item["request_id"] for item in cli(root, registry, "builder", "read")["peer_returns"]["items"]] == [rid]


def test_operation_replay_conflicts_and_independent_requests(scenario):
    root, registry, brief, _, _, _, parent = scenario

    def send():
        return request(
            root, registry, "delivery", "builder", "reviewer", "review-1", brief, parent
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda _: send(), range(4)))
    assert sum(not row["replayed"] for row in receipts) == 1
    # Ordinary SQLite sends must not add names to the legacy return-discovery directory.
    assert not list((_root(root) / "peer-operations").glob("*/*"))
    with pytest.raises(ValueError, match="identity conflict"):
        request(
            root, registry, "delivery", "builder", "analyst", "review-1", brief, parent
        )
    with pytest.raises(ValueError, match="identity conflict"):
        request(
            root,
            registry,
            "delivery",
            "builder",
            "reviewer",
            "review-1",
            {**brief, "purpose": "Changed"},
            parent,
        )
    rid = receipts[0]["request_id"]
    with pytest.raises(ValueError, match="scope mismatch"):
        consume_return(root, "delivery", "analyst", rid,
            turn_instance_id="turn-invalid", disposition="accepted")
    with pytest.raises(ValueError, match="read the peer conclusion"):
        consume_return(root, "delivery", "builder", rid,
            turn_instance_id="turn-invalid", disposition="accepted")
    with pytest.raises(ValueError, match="different"):
        request(root, registry, "delivery", "builder", "builder", "self", brief)
    with pytest.raises(ValueError, match="registered"):
        request(root, registry, "delivery", "builder", "unknown", "other", brief)
    with pytest.raises((ValueError, OSError)):
        request(
            root,
            registry,
            "delivery",
            "analyst",
            "reviewer",
            "stolen-parent",
            brief,
            parent,
        )


@pytest.mark.parametrize("registered_locally", [False, True])
@pytest.mark.parametrize("surface", ["codex-app", "codex-app-ssh"])
@pytest.mark.parametrize("select_surface", [False, True])
def test_cli_cross_goal_peer_failure_is_typed_and_records_no_delivery(
    scenario, registered_locally, surface, select_surface
):
    root, registry, brief, *_ = scenario
    data = json.loads(registry.read_text())
    if not registered_locally:
        data["goals"][0]["coordination"]["registered_agents"].remove("reviewer")
    data["goals"].append({
        "id": "other-goal", "repo": str(root),
        "coordination": {
            "registered_agents": ["reviewer"],
            "thread_agent_bindings": [{
                "agent_id": "reviewer", "host_surface": surface,
                "thread_id": "foreign-review-task",
            }],
        },
    })
    registry.write_text(json.dumps(data))
    registry_before = registry.read_bytes()
    brief_path = root / "cross-goal-review.json"
    brief_path.write_text(json.dumps(brief))
    ledger = _root(root)
    before = {path.relative_to(ledger): path.read_bytes() for path in ledger.rglob("*.json")}
    assert before, "The fixture must contain a real Inbox record before checking no writes."

    result = cli(
        root,
        registry,
        "builder",
        "request",
        "--peer-agent-id",
        "reviewer",
        "--require-host-route",
        "--peer-thread-link",
        "codex://threads/foreign-review-task",
        *(["--peer-host-surface", surface] if select_surface else []),
        "--operation-id",
        "cross-goal-review",
        "--brief-file",
        str(brief_path),
        ok=False,
    )

    assert result["error_code"] == "peer_request_same_goal_required"
    assert result["host_delivery"]["status"] == "not_attempted"
    assert "next Turn" in result["recommended_action"]
    assert "submission receipt" in result["recommended_action"]
    assert "request_id" not in result
    after = {path.relative_to(ledger): path.read_bytes() for path in ledger.rglob("*.json")}
    assert after == before
    assert registry.read_bytes() == registry_before


@pytest.mark.parametrize(
    ("case", "host_surface"),
    [
        ("unknown", None),
        ("invalid", None),
        ("wrong-agent", None),
        ("ambiguous", None),
        ("no-host-selection", None),
        ("wrong-surface", "codex-app-ssh"),
        ("wrong-surface", "lark"),
        ("wrong-surface", "claude-code"),
        ("wrong-surface", "unknown-host"),
        pytest.param("wrong-surface", "", id="empty-host"),
        pytest.param("wrong-surface", "codex-app ", id="host-with-trailing-space"),
    ],
)
def test_cli_unconfirmed_foreign_link_keeps_original_route_refusal(scenario, case, host_surface):
    root, registry, brief, *_ = scenario
    data = json.loads(registry.read_text())
    foreign = {
        "id": "other-goal", "repo": str(root),
        "coordination": {
            "registered_agents": ["reviewer", "analyst"],
            "thread_agent_bindings": [{
                "agent_id": "analyst" if case == "wrong-agent" else "reviewer",
                "host_surface": "codex-app", "thread_id": "foreign-review-task",
            }],
        },
    }
    data["goals"].append(foreign)
    if case == "ambiguous":
        data["goals"].append({**foreign, "id": "third-goal"})
    registry.write_text(json.dumps(data))
    registry_before = registry.read_bytes()
    ledger = _root(root)
    before = {path.relative_to(ledger): path.read_bytes() for path in ledger.rglob("*.json")}
    assert before, "The fixture must contain a real Inbox record before checking no writes."
    path = root / "unconfirmed-review.json"
    path.write_text(json.dumps(brief))
    link = {
        "unknown": "codex://threads/unknown-review-task",
        "invalid": "codex://settings",
    }.get(case, "codex://threads/foreign-review-task")
    route_args = [] if case == "no-host-selection" else ["--require-host-route"]
    if host_surface is not None:
        route_args += ["--peer-host-surface", host_surface]
    result = cli(root, registry, "builder", "request", "--peer-agent-id", "reviewer",
                 "--operation-id", "unconfirmed-review", "--brief-file", str(path),
                 "--peer-thread-link", link, *route_args, ok=False)

    expected = {
        "no-host-selection": "peer host selection requires --require-host-route",
        "invalid": "peer host route unavailable: invalid_thread_link; no request was recorded",
    }.get(
        case,
        "peer host route not_authorized: thread_not_bound_to_peer; no request was recorded",
    )
    assert result == {"ok": False, "error": expected}
    assert {p.relative_to(ledger): p.read_bytes() for p in ledger.rglob("*.json")} == before
    assert registry.read_bytes() == registry_before


@pytest.mark.parametrize(
    "change",
    [
        {"priority": "P0"},
        {"acceptance": []},
        {"constraints": "No orders"},
        {"inputs": [{"ref": "../private.txt", "description": "Invalid"}]},
        {"inputs": [{"ref": "/etc/passwd", "description": "Invalid"}]},
        {
            "inputs": [
                {"ref": "inputs/x", "description": "Invalid", "sha256": "guessed"}
            ]
        },
        {"context": "字" * 6000},
    ],
)
def test_semantic_contract_rejects_operational_keys_and_invalid_inputs(
    scenario, change
):
    _, _, brief, *_ = scenario
    with pytest.raises(ValueError):
        normalize_request(
            {"goal_id": "delivery", "agent_id": "builder", "brief": {**brief, **change}}
        )


def test_changed_missing_and_escaping_artifacts_are_explicit(scenario, tmp_path):
    root, registry, brief, *_ = scenario
    (root / "inputs/demand.csv").write_text("changed")
    assert input_readiness(registry, "delivery", brief)[0]["status"] == "changed"
    (root / "inputs/demand.csv").unlink()
    assert input_readiness(registry, "delivery", brief)[0]["status"] == "unavailable"
    try:
        (root / "inputs/demand.csv").symlink_to(root.parent / "outside.csv")
    except OSError as exc:
        if sys.platform == "win32" and exc.winerror == 1314:
            pytest.skip("Windows symlink fixture requires privileges")
        raise
    assert (
        input_readiness(registry, "delivery", brief)[0]["status"] == "outside_workspace"
    )


def test_peer_route_never_enters_external_audience_projection(scenario):
    root, registry, brief, store, session, turn, parent = scenario
    request(root, registry, "delivery", "builder", "reviewer", "review", brief, parent)
    result = query(
        root,
        registry,
        goal_ids=["delivery"],
        owner_scope=False,
        channel_id="manager.external.other",
    )
    assert result["rows"] == []
    external = store.create_session(
        goal_id="loopx-manager",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="external",
        channel_id="manager.external.other",
    )
    assert not any(
        m.get("collaboration")
        for m in project_chat_session_snapshot(root, store, external["session_id"], registry=registry)[
            "messages"
        ]
    )
    assert not returns(root, "delivery", "analyst")["items"]


def test_invalid_brief_retry_does_not_create_another_manager_request(scenario):
    root, registry, brief, _, session, turn, _ = scenario
    with pytest.raises(ValueError, match="identity conflict"):
        deliver(
            root,
            registry,
            session=session,
            turn=turn,
            request={
                "goal_id": "delivery",
                "agent_id": "builder",
                "brief": {**brief, "purpose": "Different"},
            },
        )
    assert len(pending(root, "delivery", "builder")["items"]) == 1


@pytest.mark.parametrize("exact", [False, True], ids=["legacy", "goal-instance"])
def test_input_versions_follow_receiver_worktree_and_reject_unrelated_workspace(
    scenario, tmp_path, exact,
):
    root, registry, brief, *_ = scenario
    if exact:
        from loopx.control_plane.projects.registry_codec import source_session_registry_transaction

        data = json.loads(registry.read_text())
        data["goals"][0]["goal_instance_id"] = "ginst_" + "a" * 32
        data.update(profile_id="source_session_v1", session_bindings=[], session_receipts=[], lifetime_receipts=[])
        registry = root / "exact-source" / "registry.json"
        with source_session_registry_transaction(registry, operation="test_create_exact_source", create=lambda: data) as transaction:
            transaction.commit(transaction.payload_copy())

    def git(*args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    git("init", "-b", "main")
    git("add", "inputs/demand.csv")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-m",
        "fixture",
    )
    receiver = root.parent / (root.name + "-receiver")
    git("worktree", "add", "-b", "receiver", str(receiver))
    (receiver / "inputs/demand.csv").write_text("receiver has a different version")
    result = input_readiness(registry, "delivery", brief, workspace=receiver)[0]
    assert result["status"] == "changed" and result["basis"] == "receiver_worktree"
    unrelated = root / "unrelated"
    unrelated.mkdir()
    # A non-repository directory cannot replace the registered source root.
    outside = root.parent / (root.name + "-outside")
    outside.mkdir()
    result = input_readiness(registry, "delivery", brief, workspace=outside)[0]
    assert result["status"] == "available" and result["basis"] == "goal_workspace"
    subprocess.run(["git", "-C", str(outside), "init", "-b", "main"], check=True, capture_output=True)
    (outside / "inputs").mkdir()
    (outside / "inputs/demand.csv").write_text("configured delegation version")
    result = input_readiness(registry, "delivery", brief, workspace=outside)[0]
    assert result["status"] == "available" and result["basis"] == "goal_workspace"
    result = input_readiness(
        registry,
        "delivery",
        brief,
        workspace=outside,
        configured_workspace=True,
    )[0]
    assert result["status"] == "changed" and result["basis"] == "receiver_worktree"


def test_unrelated_damaged_return_route_does_not_break_legacy_inbox(scenario):
    root, _, _, _, _, _, parent = scenario
    damaged = root / ".local/manager-context/roundtrips/unrelated.json"
    damaged.write_text("{broken")
    assert pending(root, "delivery", "builder")["items"][0]["request_id"] == parent


def test_consumption_rejects_corrupt_reply_and_receipt(scenario):
    from loopx.capabilities.manager_context import _root

    root, registry, brief, _, _, _, parent = scenario
    rid = request(
        root, registry, "delivery", "builder", "reviewer", "review", brief, parent
    )["request_id"]
    cli(root, registry, "reviewer", "read")
    cli(
        root,
        registry,
        "reviewer",
        "acknowledge",
        "--request-id",
        rid,
        "--decision",
        "adopt",
        "--reason",
        "Review",
    )
    cli(
        root,
        registry,
        "reviewer",
        "report",
        "--request-id",
        rid,
        "--reply-text",
        "Checked",
    )
    turn = "turn-peer-identity"
    read_inbox(root, registry, "delivery", "builder", turn_instance_id=turn)
    folder = _root(root) / "replies" / rid
    import sqlite3
    from contextlib import closing
    database = _root(root) / "peer-mailbox-v1/messages.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        original, = db.execute("SELECT body FROM results WHERE request_id=?", (rid,)).fetchone()
        db.execute("UPDATE results SET body=? WHERE request_id=?",
                   (json.dumps({**json.loads(original), "source_id": "other"}), rid))
    with pytest.raises(ValueError, match="identity conflict"):
        consume_return(root, "delivery", "builder", rid,
            turn_instance_id=turn, disposition="accepted")
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE results SET body=? WHERE request_id=?", (original, rid))
    consume_return(root, "delivery", "builder", rid,
        turn_instance_id=turn, disposition="accepted")
    consumed = folder / "conclusion.consumed.json"
    consumed.write_text(
        json.dumps({**json.loads(consumed.read_text()), "agent_id": "other"})
    )
    with pytest.raises(ValueError, match="scope mismatch"):
        consume_return(root, "delivery", "builder", rid,
            turn_instance_id=turn, disposition="accepted")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO fixture")
def test_special_file_read_is_bounded_and_stopped_goal_remains_readable(scenario):
    import os
    from loopx.control_plane.collaboration.peers import read_inbox
    from loopx.control_plane.goals.activation import GoalActivationState, build_goal_activation

    root, registry, brief, *_ = scenario
    (root / "inputs/demand.csv").unlink()
    os.mkfifo(root / "inputs/demand.csv")
    assert input_readiness(registry, "delivery", brief)[0]["status"] == "unavailable"
    config = json.loads(registry.read_text())
    config["goals"][0]["activation"] = build_goal_activation(
        state=GoalActivationState.STOPPED,
        updated_at="2026-10-06T00:00:00Z",
        reason="Owner stopped the Goal.",
    )
    registry.write_text(json.dumps(config))
    assert read_inbox(root, registry, "delivery", "builder")["items"]
    with pytest.raises(ValueError, match="stopped"):
        request(root, registry, "delivery", "builder", "reviewer", "stopped", brief)


def test_canonical_stopped_goal_rejects_peer_request_before_any_write(scenario):
    root, registry, brief, *_ = scenario
    config = json.loads(registry.read_text())
    goal = config["goals"][0]
    goal.pop("status", None)
    goal["activation"] = {
        "schema_version": "loopx_goal_activation_v1",
        "state": "stopped",
        "updated_at": "2026-10-06T00:00:00Z",
        "reason": "Owner stopped the Goal.",
    }
    registry.write_text(json.dumps(config))
    state_root = root / ".local/manager-context"
    before = {
        path.relative_to(state_root): path.read_bytes()
        for path in state_root.rglob("*.json")
    }

    with pytest.raises(ValueError, match="stopped"):
        request(
            root,
            registry,
            "delivery",
            "builder",
            "reviewer",
            "canonical-stopped",
            brief,
        )

    assert {
        path.relative_to(state_root): path.read_bytes()
        for path in state_root.rglob("*.json")
    } == before


def test_nested_coordinators_return_to_each_immediate_requester(scenario):
    """Worker -> coordinator -> specialist works without a manager root request."""
    root, registry, brief, *_ = scenario
    outer = request(
        root, registry, "delivery", "builder", "reviewer", "delegate", brief
    )["request_id"]
    cli(root, registry, "reviewer", "read")
    cli(
        root,
        registry,
        "reviewer",
        "acknowledge",
        "--request-id",
        outer,
        "--decision",
        "adopt",
        "--reason",
        "Coordinate the specialist audit",
    )
    inner = request(
        root, registry, "delivery", "reviewer", "analyst", "specialist", brief, outer
    )["request_id"]
    received = cli(root, registry, "analyst", "read")["items"][0]
    assert received["inherited_context"]["request_id"] == outer
    assert received["source_agent_id"] == "reviewer"
    cli(
        root,
        registry,
        "analyst",
        "acknowledge",
        "--request-id",
        inner,
        "--decision",
        "adopt",
        "--reason",
        "Check specialty",
    )
    cli(
        root,
        registry,
        "analyst",
        "report",
        "--request-id",
        inner,
        "--reply-text",
        "Specialist findings",
    )
    assert not returns(root, "delivery", "builder")["items"]
    assert (
        read_inbox(root, registry, "delivery", "reviewer", turn_instance_id="turn-inner")["peer_returns"]["items"][0][
            "request_id"
        ]
        == inner
    )
    consume_return(root, "delivery", "reviewer", inner,
        turn_instance_id="turn-inner", disposition="accepted")
    cli(
        root,
        registry,
        "reviewer",
        "report",
        "--request-id",
        outer,
        "--reply-text",
        "Specialist findings independently assessed",
    )
    assert (
        read_inbox(root, registry, "delivery", "builder", turn_instance_id="turn-outer")["peer_returns"]["items"][0]["request_id"]
        == outer
    )
    consume_return(root, "delivery", "builder", outer,
        turn_instance_id="turn-outer", disposition="accepted")
    assert not returns(root, "delivery", "builder")["items"]


def test_peer_updates_have_independent_read_and_consumption_receipts(scenario):
    from loopx.capabilities.manager_context import acknowledge
    from loopx.control_plane.collaboration.peers import return_result

    root, registry, brief, _, _, _, parent = scenario
    peer = request(root, registry, "delivery", "builder", "reviewer", "update-review", brief, parent)
    rid = peer["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Review accepted")
    return_result(root, "delivery", "reviewer", rid, "Waiting for evidence.")
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=4) as executor:
        updates = list(executor.map(lambda _: return_result(root, "delivery", "reviewer", rid, "Evidence checked; review complete.", update_id="evidence-ready"), range(4)))
    update = updates[0]
    assert {item["result_key"] for item in updates} == {update["result_key"]}
    with pytest.raises(ValueError, match="read the peer"):
        consume_return(root, "delivery", "builder", rid, result_key=update["result_key"],
            turn_instance_id="turn-updates", disposition="accepted")
    page = read_inbox(root, registry, "delivery", "builder", turn_instance_id="turn-updates")
    offered = page["peer_returns"]["items"]
    assert [item["text"] for item in offered] == ["Waiting for evidence.", "Evidence checked; review complete."]
    consume_return(root, "delivery", "builder", rid,
        turn_instance_id="turn-updates", disposition="accepted")
    assert [item["result_key"] for item in returns(root, "delivery", "builder")["items"]] == [update["result_key"]]
    consume_return(root, "delivery", "builder", rid, result_key=update["result_key"],
        turn_instance_id="turn-updates", disposition="accepted")
    assert returns(root, "delivery", "builder")["items"] == []
    assert return_result(root, "delivery", "reviewer", rid, "Evidence checked; review complete.", update_id="evidence-ready")["result_key"] == update["result_key"]
    assert returns(root, "delivery", "builder")["items"] == []


def test_peer_update_batches_sqlite_history_and_keeps_legacy_results(scenario, monkeypatch):
    from contextlib import closing
    import sqlite3

    from loopx.capabilities.manager_context import acknowledge
    from loopx.control_plane.collaboration import peer_mailbox
    from loopx.control_plane.collaboration.inbox import _root
    from loopx.control_plane.collaboration.peers import return_result

    root, registry, brief, _, _, _, parent = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "mixed-history", brief, parent)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Review accepted")
    return_result(root, "delivery", "reviewer", rid, "First observation.")
    update = return_result(root, "delivery", "reviewer", rid, "Second observation.", update_id="second")
    folder = _root(root) / "replies" / rid
    key = update["result_key"]
    with closing(sqlite3.connect(_root(root) / peer_mailbox.DATABASE)) as db, db:
        original, = db.execute("SELECT body FROM results WHERE request_id=? AND result_key='conclusion'", (rid,)).fetchone()
        db.execute("DELETE FROM results WHERE request_id=? AND result_key='conclusion'", (rid,))
    (folder / "conclusion.json").write_text(original)
    (folder / (key + ".json")).write_text("unreadable compatibility copy")

    original_read = peer_mailbox._read
    history_reads = []

    def observe_read(root, query, args):
        if "FROM results WHERE request_id=" in query and args[0] == rid:
            history_reads.append(query)
        return original_read(root, query, args)

    monkeypatch.setattr(peer_mailbox, "_read", observe_read)
    result = return_result(root, "delivery", "reviewer", rid, "Third observation.", update_id="third")
    assert len(history_reads) == 1, history_reads
    assert result["result_key"] != key
    assert [item["text"] for item in returns(root, "delivery", "builder")["items"]] == [
        "First observation.", "Second observation.", "Third observation.",
    ]
    (folder / "conclusion.json").write_text(json.dumps({**json.loads(original), "source_id": "wrong-source"}))
    with pytest.raises(ValueError, match="result receipt identity"):
        return_result(root, "delivery", "reviewer", rid, "Fourth observation.", update_id="fourth")


def test_peer_update_rejects_another_results_read_and_consumption_receipts(scenario):
    from loopx.capabilities.manager_context import acknowledge
    from loopx.control_plane.collaboration.peers import return_result

    root, registry, brief, _, _, _, parent = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "update-review", brief, parent)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Accepted")
    return_result(root, "delivery", "reviewer", rid, "Draft ready.")
    read_inbox(root, registry, "delivery", "builder", turn_instance_id="turn-first-update")
    consume_return(root, "delivery", "builder", rid,
        turn_instance_id="turn-first-update", disposition="accepted")
    update = return_result(root, "delivery", "reviewer", rid, "Review complete.", update_id="reviewed")
    folder = root / ".local/manager-context/replies" / rid
    delivery = folder / (update["result_key"] + ".delivery.json")
    prior = json.loads((folder / "conclusion.delivery.json").read_text())
    for wrong in (prior, {**prior, "result_key": update["result_key"], "request_id": "a" * 64}):
        delivery.write_text(json.dumps(wrong))
        with pytest.raises(ValueError, match="read the peer"):
            consume_return(root, "delivery", "builder", rid, result_key=update["result_key"],
                turn_instance_id="turn-first-update", disposition="accepted")
    consumed = folder / (update["result_key"] + ".consumed.json")
    consumed.write_bytes((folder / "conclusion.consumed.json").read_bytes())
    with pytest.raises(ValueError, match="receipt scope"):
        returns(root, "delivery", "builder")


@pytest.mark.parametrize("during_backoff", ["release", "rebind", "keep_busy"])
def test_peer_update_acknowledgement_retries_history_read_outside_goal_fence(
    scenario, monkeypatch, during_backoff,
):
    import sqlite3
    from contextlib import closing

    from loopx.control_plane.collaboration import peer_mailbox
    from loopx.control_plane.goals.source_session_registry_state import guard_path
    from loopx.file_lock import exclusive_cross_runtime_file_lock

    root, registry, brief, *_ = scenario
    document = json.loads(registry.read_text())
    document.update(schema_version="0.1", profile_id="source_session_v1", session_bindings=[],
                    session_receipts=[], lifetime_receipts=[])
    document["goals"][0]["goal_instance_id"] = "ginst_" + "a" * 32
    registry.write_text(json.dumps(document), encoding="utf-8")
    rid = request(root, registry, "delivery", "builder", "reviewer", "busy-update-ack", brief)["request_id"]
    cli(root, registry, "reviewer", "acknowledge", "--request-id", rid, "--decision", "adopt",
        "--reason", "Review accepted")
    cli(root, registry, "reviewer", "report", "--request-id", rid, "--reply-text", "First observation.")
    update = cli(root, registry, "reviewer", "report", "--request-id", rid,
                 "--reply-text", "Second observation.", "--update-id", "second")
    key = update["result_key"]
    turn = "busy-update-ack-turn"
    observed = read_inbox(root, registry, "delivery", "builder", turn_instance_id=turn)["peer_returns"]["items"]
    readback, = [item for item in observed if item.get("result_key") == key]
    args = ("--request-id", rid, "--result-key", key, "--turn-instance-id", turn,
            "--read-token", readback["read_token"], "--disposition", "accepted")
    database = _root(root) / peer_mailbox.DATABASE
    native_read = peer_mailbox._read
    backoffs = []
    history_locks = []
    with closing(sqlite3.connect(database)) as blocker:
        def contend(owner, query, args):
            if query.startswith("SELECT result_key, body FROM results") and args[0] == rid and (
                not history_locks or during_backoff == "keep_busy"
            ):
                blocker.execute("BEGIN EXCLUSIVE")
                history_locks.append(True)
            return native_read(owner, query, args)

        def release(delay):
            backoffs.append(delay)
            with exclusive_cross_runtime_file_lock(guard_path(registry, "delivery"), timeout_seconds=0):
                assert blocker.execute(
                    "SELECT consumed FROM results WHERE request_id=? AND result_key=?", (rid, key),
                ).fetchone() == (None,)
                if during_backoff == "rebind":
                    document["goals"][0]["goal_instance_id"] = "ginst_" + "b" * 32
                    registry.write_text(json.dumps(document), encoding="utf-8")
                blocker.rollback()

        with monkeypatch.context() as fault:
            fault.setattr(peer_mailbox, "_read", contend)
            fault.setattr(peer_mailbox, "_LOCK_WAIT_SECONDS", 0)
            fault.setattr(peer_mailbox, "sleep", release)
            outcome = cli(root, registry, "builder", "acknowledge-return", *args, ok=during_backoff == "release")
        blocker.rollback()
        if during_backoff == "keep_busy":
            assert len(history_locks) == 5 and len(backoffs) == 4
            assert outcome["error"].startswith("io_busy: ") and "SQLITE_BUSY" in outcome["error"]
            assert blocker.execute(
                "SELECT consumed FROM results WHERE request_id=? AND result_key=?", (rid, key),
            ).fetchone() == (None,)
            outcome = cli(root, registry, "builder", "acknowledge-return", *args)
        else:
            assert len(history_locks) == len(backoffs) == 1
        terminal, = blocker.execute(
            "SELECT consumed FROM results WHERE request_id=? AND result_key=?", (rid, key),
        ).fetchone()
    if during_backoff == "rebind":
        assert "Goal changed" in outcome["error"]
        assert terminal is None
    else:
        assert outcome["status"] == "consumed"
        saved = json.loads(terminal)
        assert saved["turn_instance_id"] == turn and saved["disposition"] == "accepted"
        assert cli(root, registry, "builder", "acknowledge-return", *args)["replay"] is True


def test_a_failed_input_readiness_leaves_no_read_receipt(scenario, monkeypatch):
    """A read that did not complete is not a delivered read.

    #5511 reported that the Windows readiness crash left the request already
    looking read in `reads/`. That ordering was real: 025be07e3 later committed
    inbox reads after response validation instead of before it, and nothing has
    held the new ordering since. A receipt is evidence of a completed read only,
    so a raising readiness probe must leave `reads/` untouched and the next
    completed read must record it.
    """

    from loopx.control_plane.collaboration import peers
    from loopx.control_plane.collaboration.inbox import _root

    root, registry, _, _, _, _, request_id = scenario
    receipt = _root(root) / "reads" / f"{request_id}.json"

    def _fail_readiness(*args, **kwargs):
        raise AttributeError("module 'os' has no attribute 'O_NONBLOCK'")

    monkeypatch.setattr(peers, "_input_readiness_for_goal", _fail_readiness)
    with pytest.raises(AttributeError, match="O_NONBLOCK"):
        peers.read_inbox(root, registry, "delivery", "builder")
    assert not receipt.exists()

    monkeypatch.undo()
    assert peers.read_inbox(root, registry, "delivery", "builder")["items"]
    assert receipt.is_file()

@pytest.mark.skipif(sys.platform != "win32", reason="Win32 extended path regression")
def test_peer_exchange_survives_long_private_store_paths(scenario):
    root, registry, brief, *_ = scenario
    from loopx.control_plane.collaboration.inbox import _root

    long_root = root / ("nested-runtime-" * 7)
    packet = root / "long-path-brief.json"
    packet.write_text(json.dumps(brief))
    args = ("--peer-agent-id", "reviewer", "--operation-id", "long-path-review",
            "--brief-file", str(packet))
    sent = cli(long_root, registry, "builder", "request", *args)
    rid = sent["request_id"]
    assert cli(long_root, registry, "reviewer", "read")["items"][0]["request_id"] == rid
    cli(long_root, registry, "reviewer", "acknowledge", "--request-id", rid,
        "--decision", "adopt", "--reason", "Reviewing the pinned artifact")
    cli(long_root, registry, "reviewer", "report", "--request-id", rid,
        "--phase", "conclusion", "--reply-text", "Independent review complete")
    assert cli(long_root, registry, "builder", "read")["peer_returns"]["items"][0]["request_id"] == rid
    read_inbox(long_root, registry, "delivery", "builder", turn_instance_id="turn-long")
    cli(long_root, registry, "builder", "acknowledge-return", "--request-id", rid,
        "--turn-instance-id", "turn-long", "--disposition", "accepted")
    replay = cli(long_root, registry, "builder", "request", *args)
    assert replay["replayed"] and replay["request_id"] == rid
    requests = [path for path in (_root(long_root) / "entries").glob("*/*.json") if path.stem == rid]
    assert len(requests) == 1 and len(str(requests[0])) > 260


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 binary input regression")
def test_peer_binary_artifact_preserves_crlf_and_ctrl_z_digest(scenario):
    root, registry, brief, *_ = scenario
    content = b"before\r\n\x1aafter\r\n\x00\xff"
    artifact = root / "inputs" / "packet.bin"
    artifact.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    brief = {**brief, "inputs": [{"ref": "inputs/packet.bin",
        "description": "Binary fixture", "sha256": digest}]}
    packet = root / "binary-brief.json"
    packet.write_text(json.dumps(brief), encoding="utf-8")
    sent = cli(root, registry, "builder", "request", "--peer-agent-id", "reviewer",
        "--operation-id", "binary-review", "--brief-file", str(packet))
    item = cli(root, registry, "reviewer", "read")["items"][0]
    assert item["request_id"] == sent["request_id"]
    [readiness] = item["input_readiness"]
    assert readiness["status"] == "available"
    assert readiness["observed_sha256"] == readiness["expected_sha256"] == digest
    assert readiness["content_supplied"] is False


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 workspace input path regression")
def test_peer_read_qualifies_long_workspace_input(scenario):
    import shutil

    from loopx.control_plane.runtime.file_paths import windows_extended_path

    root, registry, brief, *_ = scenario
    long_ref = "inputs/" + "/".join(("a" * 65, "b" * 65, "c" * 65))
    long_directory = windows_extended_path(root / long_ref)
    long_directory.mkdir(parents=True)
    outside = root.parent / "outside-inputs"
    try:
        content = b"before\r\n\x1aafter\r\n\x00\xff"
        artifact = long_directory / "packet.bin"
        changed = long_directory / "changed.bin"
        artifact.write_bytes(content)
        changed.write_bytes(content)
        expected = hashlib.sha256(content).hexdigest()
        outside.mkdir()
        (outside / "secret.bin").write_bytes(b"outside-secret")
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(long_directory / "junction"), str(outside)],
            check=True, capture_output=True, text=True,
        )
        assert len(str(root / long_ref / "packet.bin")) > 260
        inputs = [
            {"ref": long_ref + "/packet.bin", "description": "Long input", "sha256": expected},
            {"ref": long_ref + "/changed.bin", "description": "Changed input", "sha256": "0" * 64},
            {"ref": long_ref + "/missing.bin", "description": "Missing input", "sha256": expected},
            {"ref": long_ref + "/junction/secret.bin", "description": "Outside input",
             "sha256": hashlib.sha256(b"outside-secret").hexdigest()},
        ]
        packet = root / "long-input-brief.json"
        packet.write_text(json.dumps({**brief, "inputs": inputs}), encoding="utf-8")
        sent = cli(root, registry, "builder", "request", "--peer-agent-id", "reviewer",
                   "--operation-id", "long-workspace-input", "--brief-file", str(packet))
        item = cli(root, registry, "reviewer", "read")["items"][0]
        assert item["request_id"] == sent["request_id"]
        readiness = item["input_readiness"]
        assert [row["status"] for row in readiness] == [
            "available", "changed", "unavailable", "outside_workspace"
        ]
        assert readiness[0]["observed_sha256"] == readiness[0]["expected_sha256"] == expected
        assert readiness[1]["observed_sha256"] == expected
        assert readiness[3]["observed_sha256"] is None
        assert all(row["content_supplied"] is False for row in readiness)
        assert input_readiness(registry, "delivery", {"inputs": [{"ref": "../outside.txt"}]})[0][
            "status"
        ] == "outside_workspace"
    finally:
        long_tree = windows_extended_path(root / "inputs" / ("a" * 65))
        assert long_tree.resolve().is_relative_to(windows_extended_path(root).resolve())
        shutil.rmtree(long_tree)
        if outside.exists():
            assert outside.resolve().parent == root.parent.resolve()
            shutil.rmtree(outside)


def test_default_local_forwarding_keeps_revocations_after_original_delivery(external_scenario):
    root, registry, brief, _store, session, _turn, parent = external_scenario
    policy_path = _root(root) / "policy.json"
    policy = json.loads(policy_path.read_text())
    source = policy["sources"][session["channel_id"]]
    source.pop("local_delivery_scope")
    source.pop("targets")
    _write(policy_path, policy)
    first = request(root, registry, "delivery", "builder", "analyst", "default-hop", brief, parent)
    assert first["request_id"]
    # The source's current exceptions also protect later hops, not only Chat.
    policy["sources"][session["channel_id"]]["blocked_targets"] = [{"goal_id": "delivery", "agent_id": "reviewer"}]
    _write(policy_path, policy)
    with pytest.raises(ValueError, match="reviewer is not authorized"):
        request(root, registry, "delivery", "analyst", "reviewer", "blocked-hop", brief, first["request_id"])


def test_peer_result_outbox_and_inbox_share_one_message_after_lost_ack(scenario, monkeypatch):
    import sqlite3
    from contextlib import closing
    from loopx.control_plane.collaboration import peer_mailbox, peers
    from loopx.control_plane.collaboration.inbox import acknowledge

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "inspect", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Inspect the artifact")
    for _ in range(2):
        peers.return_result(root, "delivery", "reviewer", rid, "Inspected", registry=registry)
    database = _root(root) / peer_mailbox.DATABASE
    with closing(sqlite3.connect(database)) as db:
        rows = db.execute("""
            SELECT r.sender_scope, r.receiver_scope, m.sender_scope, m.recipient_scope, m.body
            FROM requests r JOIN results m USING(request_id) WHERE r.request_id=?
        """, (rid,)).fetchall()
    assert len(rows) == 1
    sender, receiver, result_sender, result_recipient, body = rows[0]
    assert sender != receiver and (result_sender, result_recipient) == (receiver, sender)
    assert json.loads(body)["text"] == "Inspected"

    offered = read_inbox(root, registry, "delivery", "builder", turn_instance_id="turn-one")
    assert [item["request_id"] for item in offered["peer_returns"]["items"]] == [rid]
    receipt = _root(root) / "replies" / rid / "conclusion.consumed.json"
    write = peers._write

    def lose_projection(path, value):
        if path == receipt:
            raise OSError("projection interrupted")
        write(path, value)

    def accept():
        return consume_return(root, "delivery", "builder", rid, turn_instance_id="turn-one", disposition="accepted")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(peers, "_write", lose_projection)
        with pytest.raises(OSError, match="projection interrupted"):
            accept()
    assert not receipt.exists()
    assert not cli(root, registry, "builder", "read").get("peer_returns", {}).get("items")
    assert accept()["replay"] and receipt.exists()


def test_cold_peer_roundtrip_preserves_result_at_extended_database_address(scenario):
    from loopx.control_plane.collaboration.inbox import acknowledge
    from loopx.control_plane.collaboration import peer_mailbox
    from loopx.control_plane.collaboration.peers import return_result
    from loopx.control_plane.runtime.file_paths import windows_extended_path
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "long-cold-review", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Verify the demand record")
    return_result(root, "delivery", "reviewer", rid, "Demand verified", registry=registry)

    owner = _root(root)
    source = root / ("a" * 108) / ("b" * 108) / "peer #1%"
    native_source = windows_extended_path(source)
    native_source.parent.mkdir(parents=True)
    owner.rename(native_source)
    database = native_source / peer_mailbox.DATABASE
    assert len(str(source / peer_mailbox.DATABASE)) > 260
    original = database.read_bytes()
    exported = source.with_name("export #1%")
    restored = source.with_name("import #1%")

    assert convert(source, exported, "file") == (1, 1)
    assert not (windows_extended_path(exported) / peer_mailbox.DATABASE).exists()
    assert convert(exported, restored, "sqlite") == (1, 1)
    assert database.read_bytes() == original
    windows_extended_path(restored).rename(owner)
    [result] = cli(root, registry, "builder", "read")["peer_returns"]["items"]
    assert (result["request_id"], result["text"]) == (rid, "Demand verified")


def test_writing_an_existing_peer_result_protects_the_mailbox_directory(scenario):
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE, PROVISIONED

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "existing-review", brief)["request_id"]
    cli(root, registry, "reviewer", "read")
    cli(root, registry, "reviewer", "acknowledge", "--request-id", rid, "--decision", "adopt", "--reason", "Review")
    owner = _root(root)
    marker = owner / PROVISIONED
    marker.unlink()  # Recreate the layout produced before the marker existed.

    result = cli(root, registry, "reviewer", "report", "--request-id", rid, "--reply-text", "Reviewed")
    assert result["status"] == "queued_for_requester"
    assert marker.is_file()

    mailbox = (owner / DATABASE).parent
    retained = mailbox.rename(owner.with_name("retained-mailbox"))
    failed = cli(root, registry, "builder", "read", ok=False)
    assert "Restore the existing database" in failed["error"]
    retained.rename(mailbox)
    assert [item["text"] for item in cli(root, registry, "builder", "read")["peer_returns"]["items"]] == ["Reviewed"]


def test_provisioned_mailbox_directory_cannot_be_replaced(scenario):
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "original-review", brief)["request_id"]
    owner = _root(root)
    mailbox = (owner / DATABASE).parent
    retained = mailbox.rename(owner.with_name("retained-mailbox"))

    with pytest.raises(OSError, match="restore the existing mailbox"):
        request(root, registry, "delivery", "builder", "reviewer", "next-review", brief)
    failure = cli(root, registry, "reviewer", "read", ok=False)
    assert "Restore the existing database" in failure["error"]
    for backend in ("file", "sqlite"):
        output = owner.with_name(f"incomplete-{backend}")
        with pytest.raises(OSError, match="restore the existing mailbox"):
            convert(owner, output, backend)
        assert not output.exists()
    assert not mailbox.exists()

    retained.rename(mailbox)
    assert request(root, registry, "delivery", "builder", "reviewer", "original-review", brief)["request_id"] == rid
    assert [item["request_id"] for item in cli(root, registry, "reviewer", "read")["items"]] == [rid]


@pytest.mark.parametrize("damage", ["invalid_file", "damaged_requests_page"])
def test_damaged_peer_database_requires_recovery_before_inbox_or_publication(scenario, damage):
    import sqlite3
    from contextlib import closing

    from loopx.control_plane.collaboration.inbox_turn_start import turn_start_hook
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE, PROVISIONED
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "original-review", brief)["request_id"]
    database = _root(root) / DATABASE
    original = database.read_bytes()
    if damage == "invalid_file":
        damaged = b"Unavailable mailbox data" * 64
    else:
        with closing(sqlite3.connect(database)) as db:
            page_size, = db.execute("PRAGMA page_size").fetchone()
            page, = db.execute("SELECT rootpage FROM sqlite_schema WHERE name='requests'").fetchone()
        file_bytes = bytearray(original)
        file_bytes[(page - 1) * page_size] = 0
        damaged = bytes(file_bytes)
    database.write_bytes(damaged)

    failure = cli(root, registry, "reviewer", "read", ok=False)
    assert "io_failure" in failure["error"] and "database is damaged" in failure["error"]
    if damage == "invalid_file":
        assert "database is damaged" in cli(root, registry, "reviewer", "status", ok=False)["error"]
    else:
        status = cli(root, registry, "reviewer", "status")
        assert status["coverage"]["unreadable"] == 1 and status["rows"] == []
    observation = turn_start_hook(root, registry, "delivery", "reviewer").producer()
    assert observation["status"] == "unavailable" and observation["error_code"] == "manager_context_unreadable"
    with pytest.raises(OSError, match="database is damaged.*restore"):
        request(root, registry, "delivery", "builder", "reviewer", "next-review", brief)
    assert database.read_bytes() == damaged

    # A cold snapshot may have only the committed SQLite records and marker.
    snapshot = root / "cold-source"
    snapshot_database = snapshot / DATABASE
    snapshot_database.parent.mkdir(parents=True)
    snapshot_database.write_bytes(damaged)
    (snapshot / PROVISIONED).write_bytes((_root(root) / PROVISIONED).read_bytes())
    for backend in ("sqlite", "file"):
        output = root / f"cold-damaged-{backend}"
        with pytest.raises((OSError, ValueError), match="database is damaged|integrity check failed"):
            convert(snapshot, output, backend)
        assert not output.exists() and snapshot_database.read_bytes() == damaged

    snapshot_database.write_bytes(original)
    validated = root / "cold-validated-sqlite"
    assert convert(snapshot, validated, "sqlite") == (0, 0)
    assert (validated / DATABASE).read_bytes() == snapshot_database.read_bytes() == original

    database.write_bytes(original)
    assert request(root, registry, "delivery", "builder", "reviewer", "original-review", brief)["request_id"] == rid
    assert [item["request_id"] for item in cli(root, registry, "reviewer", "read")["items"]] == [rid]


def test_cold_sqlite_copy_rejects_an_unrelated_sqlite_schema(tmp_path):
    import sqlite3
    from contextlib import closing

    from loopx.control_plane.collaboration.peer_mailbox import DATABASE
    from scripts.convert_peer_mailbox import convert

    snapshot, output = tmp_path / "unrelated", tmp_path / "converted"
    database = snapshot / DATABASE
    database.parent.mkdir(parents=True)
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE settings (name TEXT PRIMARY KEY)")
    original = database.read_bytes()

    with pytest.raises(ValueError, match="missing the peer mailbox tables"):
        convert(snapshot, output, "sqlite")
    assert not output.exists() and database.read_bytes() == original


@pytest.mark.parametrize("reader", ["turn_start", "storage"])
def test_read_only_peer_mailbox_recovers_an_interrupted_writer(scenario, reader):
    import sqlite3
    from contextlib import closing

    from loopx.control_plane.collaboration import peer_mailbox

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "interrupted-writer", brief)["request_id"]
    owner = _root(root)
    database = owner / peer_mailbox.DATABASE
    with closing(sqlite3.connect(database)) as db:
        db.executescript("""
            CREATE TABLE crash_pages (body BLOB);
            WITH RECURSIVE pages(i) AS (VALUES (1) UNION ALL SELECT i + 1 FROM pages WHERE i < 120)
              INSERT INTO crash_pages SELECT zeroblob(12000) FROM pages;
        """)
    writer = subprocess.run([sys.executable, "-I", "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.executescript("PRAGMA cache_size=6; PRAGMA synchronous=FULL; BEGIN IMMEDIATE;")
db.execute("UPDATE requests SET body='{}'")
db.execute("UPDATE crash_pages SET body=randomblob(12000)")
os._exit(17)
""", str(database)], capture_output=True, text=True, timeout=15)
    assert writer.returncode == 17, writer.stderr

    entry = next((owner / "entries").glob(f"*/{rid}.json"))
    journal = database.with_name(database.name + "-journal")
    assert journal.is_file()
    if reader == "turn_start":
        hook = turn_start_hook(root, registry, "delivery", "reviewer")
        assert hook.producer()["agent_read_required"]
        assert hook.context_reader()["unfinished_delegations"]["incoming_count"] == 1
        assert not journal.exists()
    restored = peer_mailbox.receiver_entry(entry)
    assert restored and restored["request_id"] == rid and restored["brief"] == brief
    assert not journal.exists()


def test_mailbox_storage_full_preserves_error_code_and_rolls_back(tmp_path):
    import sqlite3
    from contextlib import closing

    from loopx.control_plane.collaboration import peer_mailbox

    database = tmp_path / "mailbox.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE messages (body BLOB NOT NULL)")
        db.execute("INSERT INTO messages VALUES ('committed')")

    with pytest.raises(OSError, match=r"\bSQLITE_FULL\b"):
        with peer_mailbox._connection(database, write=True) as db:
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={pages}")
            db.execute("INSERT INTO messages VALUES ('uncommitted')")
            db.execute("INSERT INTO messages VALUES (zeroblob(65536))")

    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT body FROM messages").fetchall() == [("committed",)]


def test_first_mailbox_request_can_retry_after_schema_write_fails(scenario, monkeypatch, capsys):
    from loopx.control_plane.collaboration import peer_mailbox
    from loopx.entrypoint import main

    root, registry, brief, *_ = scenario
    brief_path = root / "first-peer-request.json"
    brief_path.write_text(json.dumps(brief), encoding="utf-8")
    send = ("--peer-agent-id", "reviewer", "--operation-id", "first-peer-request", "--brief-file", str(brief_path))
    with monkeypatch.context() as exhausted:
        exhausted.setattr(peer_mailbox, "_SCHEMA", "PRAGMA max_page_count=1;\n" + peer_mailbox._SCHEMA)
        assert main([
            "--runtime-root", str(root), "--registry", str(registry),
            "manager-inbox", "request", "--goal-id", "delivery", "--agent-id", "builder", *send,
        ]) == 1
    failure = json.loads(capsys.readouterr().out)
    assert failure["ok"] is False and "SQLITE_FULL" in failure["error"]
    assert not (_root(root) / peer_mailbox.DATABASE).parent.exists()
    assert cli(root, registry, "reviewer", "read")["items"] == []

    committed = cli(root, registry, "builder", "request", *send)
    assert committed["replayed"] is False
    assert cli(root, registry, "builder", "request", *send) == {**committed, "replayed": True}
    assert [item["request_id"] for item in cli(root, registry, "reviewer", "read")["items"]] == [committed["request_id"]]


def test_inbox_propagates_sqlite_contention_and_recovers(scenario):
    import sqlite3
    from contextlib import closing

    from loopx.control_plane.collaboration.peer_mailbox import DATABASE

    root, registry, brief, *_ = scenario
    request_id = request(root, registry, "delivery", "builder", "reviewer", "busy-inbox", brief)["request_id"]
    mailbox = _root(root)
    receipt = mailbox / "reads" / f"{request_id}.json"

    with closing(sqlite3.connect(mailbox / DATABASE)) as holder, holder:
        holder.execute("BEGIN EXCLUSIVE")
        failure = cli(root, registry, "reviewer", "read", ok=False)
        assert failure["ok"] is False and failure["error"].startswith("io_busy: ")
        assert "SQLITE_BUSY" in failure["error"]
        assert not receipt.exists()

    recovered = cli(root, registry, "reviewer", "read")
    assert [item["request_id"] for item in recovered["items"]] == [request_id]
    assert receipt.is_file()


@pytest.mark.parametrize("stage", ["receiver_read", "record_read", "returns"])
@pytest.mark.parametrize("rebind", [False, True])
def test_busy_inbox_retries_same_stage_outside_goal_fence(scenario, monkeypatch, stage, rebind):
    import sqlite3
    from collections import Counter
    from contextlib import closing

    from loopx.capabilities.manager_context import acknowledge
    from loopx.capabilities.manager_context.roundtrip import report
    from loopx.control_plane.collaboration import inbox, peer_mailbox
    from loopx.control_plane.collaboration.peers import read_turn_peer_returns
    from loopx.control_plane.goals.source_session_registry_state import guard_path
    from loopx.file_lock import exclusive_cross_runtime_file_lock

    root, registry, brief, *_ = scenario
    document = json.loads(registry.read_text())
    document.update(schema_version="0.1", profile_id="source_session_v1", session_bindings=[],
                    session_receipts=[], lifetime_receipts=[])
    document["goals"][0]["goal_instance_id"] = "ginst_" + "a" * 32
    registry.write_text(json.dumps(document), encoding="utf-8")
    rid = request(root, registry, "delivery", "builder", "reviewer", "busy-read-stage", brief)["request_id"]
    turn = "sha256:" + "b" * 64
    if stage == "returns":
        acknowledge(root, "delivery", "reviewer", rid, "adopt", "Verify the source", registry=registry)
        report(root, "delivery", "reviewer", rid, "conclusion", "Verified the source", registry=registry)

        def read():
            return read_turn_peer_returns(root, registry, "delivery", "builder", turn_instance_id=turn,
                                          caller_goal_ref=None, cursor=None)
    else:
        def read():
            return read_inbox(root, registry, "delivery", "reviewer")

    native_read = inbox.read_inbox_transaction
    calls = Counter()
    delays = []
    with closing(sqlite3.connect(_root(root) / peer_mailbox.DATABASE)) as blocker:
        def contend(root_path, payload, *, scope, **guard_options):
            operation = payload["operation"]
            if stage == "record_read" and operation == "receiver_read":
                payload = {**payload, "defer_recording": True}
                guard_options.pop("finish_goal_guard", None)
            calls[operation] += 1
            if operation == stage and calls[operation] == 1:
                blocker.execute("BEGIN EXCLUSIVE")
            return native_read(root_path, payload, scope=scope, **guard_options)

        def release(delay):
            delays.append(delay)
            with exclusive_cross_runtime_file_lock(guard_path(registry, "delivery"), timeout_seconds=0):
                if rebind:
                    document["goals"][0]["goal_instance_id"] = "ginst_" + "b" * 32
                    registry.write_text(json.dumps(document), encoding="utf-8")
                blocker.rollback()

        monkeypatch.setattr(inbox, "read_inbox_transaction", contend)
        monkeypatch.setattr(peer_mailbox, "sleep", release)
        if rebind:
            with pytest.raises(ValueError, match="Goal changed"):
                read()
            assert calls[stage] == 1
        else:
            result = read()
            assert [item["request_id"] for item in result["items"]] == [rid]
            assert calls[stage] == 2
            if stage == "returns":
                assert read()["items"][0]["read_token"] == result["items"][0]["read_token"]
        assert len(delays) == 1
        if stage == "record_read":
            assert calls["receiver_read"] == 1


@pytest.mark.parametrize("during_backoff", ["release", "read_busy", "stop", "rebind", "keep_busy"])
def test_peer_publication_rechecks_goal_after_releasing_fence_on_busy(scenario, monkeypatch, during_backoff):
    import sqlite3
    from contextlib import closing

    from loopx.control_plane.collaboration import peer_mailbox
    from loopx.control_plane.goals.activation import build_goal_activation
    from loopx.control_plane.goals.source_session_registry_state import guard_path
    from loopx.file_lock import exclusive_cross_runtime_file_lock

    root, registry, brief, *_ = scenario
    document = json.loads(registry.read_text())
    document.update(schema_version="0.1", profile_id="source_session_v1", session_bindings=[],
                    session_receipts=[], lifetime_receipts=[])
    document["goals"][0]["goal_instance_id"] = "ginst_" + "a" * 32
    registry.write_text(json.dumps(document), encoding="utf-8")
    request(root, registry, "delivery", "builder", "reviewer", "seed-mailbox", brief)
    database = _root(root) / peer_mailbox.DATABASE
    attempts = []
    with closing(sqlite3.connect(database)) as blocker:
        blocker.execute("BEGIN EXCLUSIVE" if during_backoff == "read_busy" else "BEGIN IMMEDIATE")

        def release_before_retry(delay):
            attempts.append(delay)
            with exclusive_cross_runtime_file_lock(guard_path(registry, "delivery"), timeout_seconds=0):
                if during_backoff == "stop":
                    document["goals"][0]["activation"] = build_goal_activation(
                        state="stopped", updated_at="2025-01-01T00:00:00Z", reason="fixture")
                    registry.write_text(json.dumps(document), encoding="utf-8")
                elif during_backoff == "rebind":
                    document["goals"][0]["goal_instance_id"] = "ginst_" + "b" * 32
                    registry.write_text(json.dumps(document), encoding="utf-8")
                if during_backoff != "keep_busy":
                    blocker.rollback()

        monkeypatch.setattr(peer_mailbox, "sleep", release_before_retry)
        monkeypatch.setattr(peer_mailbox, "_LOCK_WAIT_SECONDS", 0)
        payload = (root, registry, "delivery", "builder", "reviewer", "retry-publish", brief)
        if during_backoff == "stop":
            with pytest.raises(ValueError, match="stopped"):
                request(*payload)
        elif during_backoff == "rebind":
            with pytest.raises(ValueError, match="Goal changed"):
                request(*payload)
        elif during_backoff == "keep_busy":
            with pytest.raises(peer_mailbox.PeerMailboxBusyError, match="^io_busy:.*SQLITE_BUSY"):
                request(*payload)
        else:
            first = request(*payload)
            assert not first["replayed"]
            assert request(*payload) == {**first, "replayed": True}
        assert len(attempts) == (4 if during_backoff == "keep_busy" else 1)
        published = during_backoff in {"release", "read_busy"}
        assert blocker.execute("SELECT count(*) FROM requests").fetchone() == (2 if published else 1,)


def test_peer_publish_confirms_commit_without_reopening_busy_database(scenario, monkeypatch):
    import sqlite3
    from contextlib import closing

    from loopx.control_plane.collaboration import peer_mailbox, peers

    root, registry, brief, *_ = scenario
    request(root, registry, "delivery", "builder", "reviewer", "seed-mailbox", brief)
    database = _root(root) / peer_mailbox.DATABASE
    send = (root, registry, "delivery", "builder", "reviewer", "busy-readback", brief)
    write = peers._write_file
    with closing(sqlite3.connect(database)) as blocker:
        def lock_after_projection(path, value):
            write(path, value)
            if path.parent.parent.name == "entries":
                blocker.execute("BEGIN EXCLUSIVE")

        with monkeypatch.context() as busy:
            busy.setattr(peers, "_write_file", lock_after_projection)
            busy.setattr(peer_mailbox, "_LOCK_WAIT_SECONDS", 0)
            busy.setattr(peer_mailbox, "sleep", lambda delay: pytest.fail("repeated a committed publication"))
            sent = request(*send)
            assert sent["ok"] and not sent["replayed"]
        blocker.rollback()
        assert request(*send) == {**sent, "replayed": True}
        assert blocker.execute("SELECT count(*) FROM requests").fetchone() == (2,)


@pytest.mark.parametrize("action", ["acknowledge", "report", "acknowledge-return"])
@pytest.mark.parametrize("during_backoff", ["release", "read_busy", "rebind", "revoke_agent", "keep_busy"])
def test_peer_receipt_cli_releases_fences_and_preserves_identity_on_busy(
    scenario, monkeypatch, capsys, action, during_backoff,
):
    import sqlite3
    from contextlib import closing

    from loopx.capabilities.manager_context import acknowledge
    from loopx.capabilities.manager_context.roundtrip import report
    from loopx.control_plane.collaboration import peer_mailbox
    from loopx.control_plane.collaboration.peers import read_turn_peer_returns
    from loopx.control_plane.goals.source_session_registry_state import guard_path
    from loopx.entrypoint import main
    from loopx.file_lock import exclusive_cross_runtime_file_lock

    root, registry, brief, *_ = scenario
    document = json.loads(registry.read_text())
    document.update(schema_version="0.1", profile_id="source_session_v1", session_bindings=[],
                    session_receipts=[], lifetime_receipts=[])
    document["goals"][0]["goal_instance_id"] = "ginst_" + "a" * 32
    registry.write_text(json.dumps(document), encoding="utf-8")
    request_id = request(root, registry, "delivery", "builder", "reviewer", "retry-return", brief)["request_id"]
    agent = "reviewer"
    if action != "acknowledge":
        acknowledge(root, "delivery", agent, request_id, "adopt", "Review the input", registry=registry)
    if action == "acknowledge":
        options = ["--decision", "adopt", "--reason", "Review the input"]
    elif action == "report":
        options = ["--reply-text", "Independent review complete"]
    else:
        agent = "builder"
        report(root, "delivery", "reviewer", request_id, "conclusion", "Independent review complete",
               registry=registry)
        turn = "sha256:" + "a" * 64
        page = read_turn_peer_returns(root, registry, "delivery", agent, turn_instance_id=turn,
                                      caller_goal_ref=None, cursor=None)
        token = page["items"][0]["read_token"]
        options = ["--turn-instance-id", turn, "--disposition", "accepted", "--read-token", token]

    command = ["--runtime-root", str(root), "--registry", str(registry), "manager-inbox",
               action, "--goal-id", "delivery", "--agent-id", agent, "--request-id", request_id, *options]
    database = _root(root) / peer_mailbox.DATABASE
    request_guard = _root(root) / "request-locks" / request_id
    delays = []
    failure = during_backoff in {"rebind", "revoke_agent", "keep_busy"}
    with closing(sqlite3.connect(database)) as blocker:
        blocks_reads = action == "acknowledge" or during_backoff == "read_busy"
        blocker.execute("BEGIN EXCLUSIVE" if blocks_reads else "BEGIN IMMEDIATE")

        def release_between_attempts(delay):
            delays.append(delay)
            with exclusive_cross_runtime_file_lock(guard_path(registry, "delivery"), timeout_seconds=0), \
                    exclusive_cross_runtime_file_lock(request_guard, timeout_seconds=0):
                if during_backoff == "rebind":
                    document["goals"][0]["goal_instance_id"] = "ginst_" + "b" * 32
                if during_backoff == "revoke_agent":
                    document["goals"][0]["coordination"]["registered_agents"].remove(agent)
                if during_backoff in {"rebind", "revoke_agent"}:
                    registry.write_text(json.dumps(document), encoding="utf-8")
                if during_backoff != "keep_busy":
                    blocker.rollback()

        monkeypatch.setattr(peer_mailbox, "sleep", release_between_attempts)
        monkeypatch.setattr(peer_mailbox, "_LOCK_WAIT_SECONDS", 0)
        assert main(command) == int(failure)
        outcome = json.loads(capsys.readouterr().out)
        assert outcome["ok"] is not failure
        if during_backoff == "rebind":
            assert "Goal changed" in outcome["error"]
        if during_backoff == "revoke_agent":
            assert "requires registered Agents" in outcome["error"]
        if during_backoff == "keep_busy":
            assert "SQLITE_BUSY" in outcome["error"]
            blocker.rollback()
        assert len(delays) == (4 if during_backoff == "keep_busy" else 1)
        if action == "acknowledge":
            receipt_path = _root(root) / "decisions" / (request_id + ".json")
            assert receipt_path.exists() is not failure
            if not failure:
                receipt = receipt_path.read_bytes()
                assert json.loads(receipt)["decision"] == "adopt"
        if not failure:
            assert main(command) == 0
            repeated = json.loads(capsys.readouterr().out)
            if action == "acknowledge":
                assert repeated == outcome and receipt_path.read_bytes() == receipt
            elif action == "report":
                assert repeated == outcome and repeated["request_id"] == request_id
            else:
                assert repeated["replay"] is True
        result_keys = blocker.execute(
            "SELECT result_key, consumed IS NOT NULL FROM results WHERE request_id=?", (request_id,),
        ).fetchall()
        if action == "acknowledge":
            assert not result_keys
        elif action == "report":
            assert result_keys == ([] if failure else [("conclusion", False)])
        else:
            assert result_keys == [("conclusion", not failure)]


def test_peer_publish_rolls_back_inconsistent_readback(scenario):
    import sqlite3
    from contextlib import closing

    from loopx.control_plane.collaboration.peer_mailbox import DATABASE

    root, registry, brief, *_ = scenario
    request(root, registry, "delivery", "builder", "reviewer", "seed-mailbox", brief)
    with closing(sqlite3.connect(_root(root) / DATABASE)) as db, db:
        db.execute("""
            CREATE TRIGGER wrong_entry AFTER INSERT ON requests
            BEGIN UPDATE requests SET receiver_override = '{}' WHERE request_id = NEW.request_id; END
        """)
        with pytest.raises(ValueError, match="peer request readback failed"):
            request(root, registry, "delivery", "builder", "reviewer", "invalid-entry", brief)
        assert db.execute("SELECT count(*) FROM requests").fetchone() == (1,)


def test_cold_peer_snapshot_roundtrip_with_consumed_and_pending_results(scenario, monkeypatch):
    import sqlite3

    from loopx.control_plane.collaboration.inbox import acknowledge
    from loopx.control_plane.collaboration.peers import return_result
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE, PROVISIONED
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "inspect", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Inspect the artifact")
    return_result(root, "delivery", "reviewer", rid, "First result", registry=registry)
    return_result(root, "delivery", "reviewer", rid, "Updated result", update_id="revision", registry=registry)
    # The archived decision remains available without its compatibility file.
    decision_path = _root(root) / "decisions" / (rid + ".json")
    decision_path.unlink()
    read_inbox(root, registry, "delivery", "builder", turn_instance_id="first-turn")
    consume_return(root, "delivery", "builder", rid, turn_instance_id="first-turn", disposition="accepted")
    (_root(root) / "replies" / rid / "conclusion.consumed.json").unlink()
    owner = _root(root)
    route_projection = owner / "roundtrips" / (rid + ".json")
    assert not route_projection.exists()
    route_projection.write_text(json.dumps({"request_id": rid, "agent_id": "analyst"}))
    blocked = owner.with_name("conflicting-file-export")
    with pytest.raises(ValueError, match="conflicting file"):
        convert(owner, blocked, "file")
    assert not blocked.exists()
    route_projection.unlink()
    original = owner.with_name("original")
    owner.rename(original)
    assert convert(original, owner, "file") == (1, 2)
    assert not (owner / DATABASE).exists()
    assert json.loads(route_projection.read_text())["source_agent_id"] == "builder"
    assert (original / PROVISIONED).is_file() and not (owner / PROVISIONED).exists()
    replayed = request(root, registry, "delivery", "builder", "reviewer", "inspect", brief)
    assert replayed["replayed"] and replayed["request_id"] == rid
    assert not (owner / DATABASE).exists()
    assert [item["text"] for item in returns(root, "delivery", "builder")["items"]] == ["Updated result"]
    assert json.loads(decision_path.read_text())["decision"] == "adopt"
    legacy = owner.with_name("legacy")
    owner.rename(legacy)
    operation = next((legacy / "peer-operations").glob("*/*.json"))
    lock = operation.with_suffix(".lock.lock")
    lock.touch()
    other = operation.with_name("unrelated.lock.lock")
    other.touch()
    traces = []
    connect = sqlite3.connect

    def observe_connection(*args, **kwargs):
        db = connect(*args, **kwargs)
        statements = []
        traces.append(statements)
        db.set_trace_callback(statements.append)
        return db

    with monkeypatch.context() as observe:
        observe.setattr(sqlite3, "connect", observe_connection)
        assert convert(legacy, owner, "sqlite") == (1, 2)
    [writes] = [
        statements for statements in traces
        if any(sql.lstrip().startswith(("INSERT INTO requests", "INSERT INTO results")) for sql in statements)
    ]
    assert writes.count("BEGIN IMMEDIATE") == writes.count("COMMIT") == 1
    assert "PRAGMA synchronous=FULL" in writes and "PRAGMA foreign_keys=ON" in writes
    assert lock.exists() and not (owner / lock.relative_to(legacy)).exists()
    assert (owner / other.relative_to(legacy)).exists()
    assert (owner / DATABASE).is_file()
    assert (owner / PROVISIONED).is_file()
    assert cli(root, registry, "reviewer", "read")["items"] == []
    assert cli(root, registry, "reviewer", "read", "--request-id", rid)["items"][0]["inbox_state"] == "settled"
    assert [item["text"] for item in cli(root, registry, "builder", "read")["peer_returns"]["items"]] == ["Updated result"]
    receipt = legacy / "replies" / rid / "conclusion.consumed.json"
    original_receipt = receipt.read_bytes()
    wrong_receiver = {**json.loads(original_receipt), "agent_id": "reviewer"}
    receipt.write_text(json.dumps(wrong_receiver))
    rejected = owner.with_name("rejected-import")
    with pytest.raises(ValueError, match="peer consumption identity conflict"):
        convert(legacy, rejected, "sqlite")
    assert not rejected.exists() and json.loads(receipt.read_text()) == wrong_receiver
    receipt.write_bytes(original_receipt)
    route = legacy / "roundtrips" / (rid + ".json")
    copied = owner.with_name("sqlite-copy")
    assert convert(owner, copied, "sqlite") == (0, 0)
    assert (copied / DATABASE).read_bytes() == (owner / DATABASE).read_bytes()
    assert (copied / route.relative_to(legacy)).read_bytes() == route.read_bytes()
    route.write_text("{}")
    blocked = owner.with_name("blocked")
    with pytest.raises(ValueError, match="return route"):
        convert(legacy, blocked, "sqlite")
    assert not blocked.exists() and route.read_text() == "{}"


@pytest.mark.parametrize("foreign_recipient", [False, True])
def test_cold_sqlite_import_rejects_stranded_peer_return_route(scenario, foreign_recipient):
    from loopx.control_plane.collaboration.inbox import acknowledge
    from loopx.control_plane.collaboration.peers import return_result
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "keep-result", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Verify the original artifact")
    return_result(root, "delivery", "reviewer", rid, "Preserve this finding", registry=registry)
    request(root, registry, "delivery", "builder", "reviewer", "independent-request", brief)

    source, output = root / "cold-file", root / "converted"
    assert convert(_root(root), source, "file") == (2, 1)
    route = source / "roundtrips" / (rid + ".json")
    route_body = json.loads(route.read_text())
    source_id = route_body["source_id"]
    if foreign_recipient:
        route.write_text(json.dumps({**route_body, "recipient": {"session_id": "unrelated"}}))
    next((source / "peer-operations").glob(f"*/{source_id.removeprefix('peer:')}.json")).unlink()
    next((source / "entries").glob(f"*/{rid}.json")).unlink()
    reply = source / "replies" / rid / "conclusion.json"
    before = {path: path.read_bytes() for path in source.rglob("*.json")}

    with pytest.raises(ValueError, match="peer return route has no matching sender operation"):
        convert(source, output, "sqlite")

    assert not output.exists()
    assert {path: path.read_bytes() for path in source.rglob("*.json")} == before
    assert route in before and reply in before


@pytest.mark.parametrize("backend", ["file", "sqlite"])
@pytest.mark.parametrize("damage", ["receiver_entry", "receiver_scope", "result_recipient", "consumption_requester"])
def test_cold_conversion_rejects_misattributed_sqlite_records(scenario, damage, backend):
    from contextlib import closing
    import sqlite3

    from loopx.capabilities.manager_context import acknowledge
    from loopx.control_plane.collaboration import peer_mailbox
    from loopx.control_plane.collaboration.peers import return_result
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "rollback-scope", brief)["request_id"]
    owner = _root(root)
    database = owner / peer_mailbox.DATABASE
    if damage in {"receiver_entry", "receiver_scope"}:
        entry_path = next((owner / "entries").glob(f"*/{rid}.json"))
        entry = peer_mailbox.receiver_entry(entry_path)
        assert entry is not None
        entry_path.unlink()
    else:
        acknowledge(root, "delivery", "reviewer", rid, "adopt", "Check the artifact")
        return_result(root, "delivery", "reviewer", rid, "Verified", registry=registry)
    if damage == "consumption_requester":
        read_inbox(root, registry, "delivery", "builder", turn_instance_id="rollback-turn")
        consume_return(root, "delivery", "builder", rid, turn_instance_id="rollback-turn", disposition="accepted")
        # Simulate a terminal transaction whose File projection was interrupted.
        (owner / "replies" / rid / "conclusion.consumed.json").unlink()

    with closing(sqlite3.connect(database)) as db, db:
        if damage == "receiver_entry":
            entry["agent_id"] = "analyst"
            db.execute("UPDATE requests SET receiver_override=? WHERE request_id=?", (json.dumps(entry), rid))
            failure = "peer receiver entry identity"
        elif damage == "receiver_scope":
            db.execute("UPDATE requests SET receiver_scope=? WHERE request_id=?", ("f" * 64, rid))
            failure = "peer receiver scope disagrees with its request"
        elif damage == "result_recipient":
            body, = db.execute("SELECT body FROM results WHERE request_id=?", (rid,)).fetchone()
            result = json.loads(body)
            result["agent_id"] = "analyst"
            db.execute("UPDATE results SET body=? WHERE request_id=?", (json.dumps(result), rid))
            failure = "peer result.*identity"
        else:
            consumed, = db.execute("SELECT consumed FROM results WHERE request_id=?", (rid,)).fetchone()
            receipt = json.loads(consumed)
            receipt["agent_id"] = "analyst"
            db.execute("UPDATE results SET consumed=? WHERE request_id=?", (json.dumps(receipt), rid))
            failure = "peer consumption identity"
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()

    before = database.read_bytes()
    output = root / "converted"
    with pytest.raises(ValueError, match=failure):
        convert(owner, output, backend)
    assert not output.exists()
    assert database.read_bytes() == before


@pytest.mark.parametrize("backend", ["sqlite", "file"])
@pytest.mark.parametrize("field", ["recipient_scope", "sender_scope", "operation"])
def test_cold_conversion_rejects_a_result_indexed_under_the_wrong_peer(scenario, backend, field):
    from contextlib import closing
    import sqlite3

    from loopx.capabilities.manager_context import acknowledge
    from loopx.control_plane.collaboration import peer_mailbox
    from loopx.control_plane.collaboration.peers import return_result
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "rollback-index", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Check original evidence")
    return_result(root, "delivery", "reviewer", rid, "Verified", registry=registry)
    owner = _root(root)
    database = owner / peer_mailbox.DATABASE
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(f"UPDATE results SET {field}=? WHERE request_id=?", ("f" * 64, rid))
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    before = database.read_bytes()

    output = root / "converted"
    with pytest.raises(ValueError, match="peer result routing index disagrees with its request"):
        convert(owner, output, backend)
    assert not output.exists()
    assert database.read_bytes() == before


def test_cold_sqlite_copy_reindexes_the_archived_decision_without_a_file(scenario):
    import sqlite3
    from contextlib import closing

    from loopx.control_plane.collaboration.inbox import acknowledge
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE
    from loopx.control_plane.collaboration.peers import return_result
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "archived-result", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Inspect the artifact", registry=registry)
    return_result(root, "delivery", "reviewer", rid, "Verified the artifact", registry=registry)
    store = _root(root)
    (store / "decisions" / (rid + ".json")).unlink()
    with closing(sqlite3.connect(store / DATABASE)) as source, source:
        [archived] = source.execute("SELECT receiver_decision FROM requests WHERE request_id=?", (rid,)).fetchone()
        assert json.loads(archived)["decision"] == "adopt"
        source.execute("UPDATE requests SET receiver_settled=0 WHERE request_id=?", (rid,))

    snapshot = root / "reindexed-copy"
    assert convert(store, snapshot, "sqlite") == (0, 0)
    with closing(sqlite3.connect(snapshot / DATABASE)) as converted:
        assert converted.execute(
            "SELECT receiver_settled, receiver_decision FROM requests WHERE request_id=?", (rid,)
        ).fetchone() == (1, archived)


@pytest.mark.parametrize("backend", ["file", "sqlite"])
@pytest.mark.parametrize("field, invalid_value", [
    ("text", ""), ("text", "x" * 20_001), ("previous_result_key", "conclusion-00000099"),
], ids=["blank", "over-limit", "missing-predecessor"])
def test_cold_conversion_rejects_unreadable_results(scenario, field, invalid_value, backend):
    import sqlite3
    from contextlib import closing

    from loopx.control_plane.collaboration.inbox import acknowledge
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE
    from loopx.control_plane.collaboration.peers import return_result
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "export-result-body", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Review the artifact")
    return_result(root, "delivery", "reviewer", rid, "The finding is ready", registry=registry)
    updated = return_result(root, "delivery", "reviewer", rid, "The revised finding is ready", registry=registry,
                            update_id="revised-finding")
    key = updated["result_key"]
    owner = _root(root)
    exported_root = root / "valid-export"
    exported = _root(exported_root)
    exported.parent.mkdir(parents=True)
    assert convert(owner, exported, backend) == ((1, 2) if backend == "file" else (0, 0))
    assert [(row["request_id"], row["text"]) for row in returns(exported_root, "delivery", "builder")["items"]] == [
        (rid, "The finding is ready"), (rid, "The revised finding is ready"),
    ]

    database = owner / DATABASE
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE results SET body=json_set(body, ?, ?) WHERE request_id=? AND result_key=?",
                   ("$." + field, invalid_value, rid, key))
        assert db.execute("SELECT consumed, delivery FROM results WHERE request_id=? AND result_key=?",
                          (rid, key)).fetchone() == (None, None)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchone()
    before = database.read_bytes()
    rejected = root / "rejected-result-export"
    with pytest.raises(ValueError, match="unverified peer result in source snapshot"):
        convert(owner, rejected, backend)
    assert not rejected.exists()
    assert database.read_bytes() == before


@pytest.mark.parametrize("backend", ["file", "sqlite"])
@pytest.mark.parametrize("damage", [None, "decision", "agent_id"])
def test_cold_conversion_validates_sqlite_only_receiver_decision(scenario, damage, backend):
    from contextlib import closing
    import sqlite3

    from loopx.control_plane.collaboration.inbox import _entry, _receipt, acknowledge
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE
    from loopx.control_plane.collaboration.peers import return_result
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    rid = request(root, registry, "delivery", "builder", "reviewer", "export-decision", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Inspect the artifact", registry=registry)
    return_result(root, "delivery", "reviewer", rid, "Verified the artifact", registry=registry)
    owner = _root(root)
    decision_path = owner / "decisions" / (rid + ".json")
    decision_path.unlink()
    row = _entry(root, "delivery", "reviewer", rid)
    database = owner / DATABASE
    with closing(sqlite3.connect(database)) as db, db:
        archived, = db.execute("SELECT receiver_decision FROM requests WHERE request_id=?", (rid,)).fetchone()
        decision = json.loads(archived)
        if damage is not None:
            db.execute("UPDATE requests SET receiver_decision=? WHERE request_id=?",
                       (json.dumps({**decision, damage: "invalid"}), rid))
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    original = database.read_bytes()
    restored = root / "restore" / ".local" / "manager-context"
    restored.parent.mkdir(parents=True)
    if damage is None:
        assert convert(owner, restored, backend) == ((1, 1) if backend == "file" else (0, 0))
        assert _receipt(restored.parents[1], "decisions", row) == (decision, None)
    else:
        assert _receipt(root, "decisions", row) == ({}, "decisions_unreadable_or_conflicting")
        with pytest.raises(ValueError, match="invalid decision receipt|receipt identity conflict"):
            convert(owner, restored, backend)
        assert not restored.exists()
    assert database.read_bytes() == original
    assert not decision_path.exists()


@pytest.mark.parametrize(
    ("source_format", "backend"),
    [("sqlite", "file"), ("file", "sqlite"), ("sqlite", "sqlite"), ("mixed", "file"), ("mixed", "sqlite"),
     ("restored", "file"), ("restored", "sqlite")],
    ids=["reverse-export", "file-import", "sqlite-copy", "legacy-export", "legacy-copy",
         "retained-consumption-export", "retained-consumption-copy"],
)
def test_cold_conversion_requires_matching_delivery_and_consumption_turn(scenario, source_format, backend):
    from contextlib import closing
    import sqlite3

    from loopx.control_plane.collaboration.inbox import acknowledge
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE
    from loopx.control_plane.collaboration.peers import read_turn_peer_returns, return_result
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    document = json.loads(registry.read_text())
    document.update(schema_version="0.1", profile_id="source_session_v1", session_bindings=[],
                    session_receipts=[], lifetime_receipts=[])
    document["goals"][0]["goal_instance_id"] = "ginst_" + "a" * 32
    registry.write_text(json.dumps(document), encoding="utf-8")
    rid = request(root, registry, "delivery", "builder", "reviewer", "cold-turn-replay", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Review the artifact", registry=registry)
    return_result(root, "delivery", "reviewer", rid, "Verified the artifact", registry=registry)
    original_turn = "sha256:" + "b" * 64
    page = read_turn_peer_returns(root, registry, "delivery", "builder",
                                  turn_instance_id=original_turn, caller_goal_ref=None, cursor=None)
    offered, = page["items"]
    token = offered["read_token"]
    sqlite_owner = _root(root)
    database = sqlite_owner / DATABASE
    before_consumption = database.read_bytes() if source_format == "restored" else None
    assert consume_return(root, "delivery", "builder", rid, registry=registry, turn_instance_id=original_turn,
                          disposition="accepted", read_token=token)["status"] == "consumed"

    file_root = root / "known-good-file"
    file_owner = _root(file_root)
    file_owner.parent.mkdir(parents=True)
    assert convert(sqlite_owner, file_owner, "file") == (1, 1)
    assert consume_return(file_root, "delivery", "builder", rid, registry=registry,
                          turn_instance_id=original_turn, disposition="accepted", read_token=token)["replay"]

    different_turn = "sha256:" + "c" * 64
    retained = f"replies/{rid}/conclusion.consumed.json"
    if source_format == "file":
        source, observed = file_owner, file_owner / retained
        consumed = json.loads(observed.read_text(encoding="utf-8"))
        observed.write_text(json.dumps({**consumed, "turn_instance_id": different_turn}), encoding="utf-8")
    elif before_consumption is not None:
        source, observed = sqlite_owner, sqlite_owner / retained
        database.write_bytes(before_consumption)
        original_receipt = observed.read_bytes()
        same_turn_root = root / "restored-same-turn"
        same_turn_owner = _root(same_turn_root)
        same_turn_owner.parent.mkdir(parents=True)
        convert(source, same_turn_owner, backend)
        assert consume_return(same_turn_root, "delivery", "builder", rid, registry=registry,
                              turn_instance_id=original_turn, disposition="accepted", read_token=token)["replay"]
        assert database.read_bytes() == before_consumption and observed.read_bytes() == original_receipt

        # A later legitimate Turn completes the result. Restore only the older database.
        observed.unlink()
        later_page = read_turn_peer_returns(root, registry, "delivery", "builder",
                                            turn_instance_id=different_turn, caller_goal_ref=None, cursor=None)
        later, = later_page["items"]
        assert consume_return(root, "delivery", "builder", rid, registry=registry, turn_instance_id=different_turn,
                              disposition="accepted", read_token=later["read_token"])["status"] == "consumed"
        database.write_bytes(before_consumption)
    else:
        source, observed = sqlite_owner, database
        (sqlite_owner / retained).unlink()
        with closing(sqlite3.connect(observed)) as db, db:
            db.execute("UPDATE results SET consumed=json_set(consumed, '$.turn_instance_id', ?) WHERE request_id=?",
                       (different_turn, rid))
            if source_format == "mixed":
                delivery = f"replies/{rid}/conclusion.delivery.json"
                (sqlite_owner / delivery).write_bytes((file_owner / delivery).read_bytes())
                db.execute("UPDATE results SET delivery=NULL WHERE request_id=?", (rid,))
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert not db.execute("PRAGMA foreign_key_check").fetchall()

    original_bytes = observed.read_bytes()
    rejected = root / "rejected-conflicting-turn"
    with pytest.raises(ValueError, match="peer delivery and consumption Turn mismatch"):
        convert(source, rejected, backend)
    assert not rejected.exists()
    assert observed.read_bytes() == original_bytes
    if before_consumption is not None:
        assert database.read_bytes() == before_consumption


@pytest.mark.parametrize("backend", ["file", "sqlite"])
@pytest.mark.parametrize("source_kind", ["sqlite", "retained-file", "both"])
@pytest.mark.parametrize(("field", "value", "error"), [
    ("request_id", "d" * 64, "peer delivery receipt identity conflict"),
    ("result_key", None, "peer delivery receipt identity conflict"),
    ("model_turn.read_token", "invalid", "peer delivery receipt has invalid Turn evidence"),
])
def test_cold_conversion_validates_unconsumed_delivery(scenario, backend, source_kind, field, value, error):
    from contextlib import closing
    import sqlite3

    from loopx.control_plane.collaboration.inbox import acknowledge
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE
    from loopx.control_plane.collaboration.peers import read_turn_peer_returns, return_result
    from scripts.convert_peer_mailbox import convert

    root, registry, brief, *_ = scenario
    document = json.loads(registry.read_text())
    document.update(schema_version="0.1", profile_id="source_session_v1", session_bindings=[],
                    session_receipts=[], lifetime_receipts=[])
    document["goals"][0]["goal_instance_id"] = "ginst_" + "a" * 32
    registry.write_text(json.dumps(document), encoding="utf-8")
    rid = request(root, registry, "delivery", "builder", "reviewer", "unconsumed-restore", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Review the artifact", registry=registry)
    return_result(root, "delivery", "reviewer", rid, "Verified the artifact", registry=registry)
    turn = "sha256:" + "b" * 64
    page = read_turn_peer_returns(root, registry, "delivery", "builder", turn_instance_id=turn,
                                  caller_goal_ref=None, cursor=None)
    offered, = page["items"]
    source = _root(root)
    database = source / DATABASE
    retained = source / "replies" / rid / "conclusion.delivery.json"
    if source_kind != "sqlite":
        with closing(sqlite3.connect(database)) as db, db:
            stored = db.execute("SELECT delivery FROM results WHERE request_id=?", (rid,)).fetchone()[0]
            receipt = json.loads(stored)
            receipt.pop("kind")  # A valid older File receipt did not require this field.
            retained.parent.mkdir(parents=True, exist_ok=True)
            retained.write_text(json.dumps(receipt), encoding="utf-8")
            if source_kind == "retained-file":
                db.execute("UPDATE results SET delivery=NULL WHERE request_id=?", (rid,))

    receipt_paths = [database, retained] if source_kind != "sqlite" else [database]
    original = [path.read_bytes() for path in receipt_paths]
    restored = root / "restored-unconsumed"
    restored_owner = _root(restored)
    restored_owner.parent.mkdir(parents=True)
    convert(source, restored_owner, backend)
    restored_page = read_turn_peer_returns(restored, registry, "delivery", "builder", turn_instance_id=turn,
                                           caller_goal_ref=None, cursor=None)
    restored_item, = restored_page["items"]
    assert restored_item["request_id"] == rid and restored_item["read_token"] == offered["read_token"]
    assert [path.read_bytes() for path in receipt_paths] == original

    if source_kind != "sqlite":
        receipt = json.loads(retained.read_text(encoding="utf-8"))
        if field == "model_turn.read_token":
            receipt["model_turn"]["read_token"] = value
        elif field == "result_key":
            del receipt["result_key"]
        else:
            receipt[field] = value
        retained.write_text(json.dumps(receipt), encoding="utf-8")
    else:
        with closing(sqlite3.connect(database)) as db, db:
            assert db.execute("UPDATE results SET delivery=json_set(delivery, ?, ?) WHERE request_id=? "
                              "AND delivery IS NOT NULL AND consumed IS NULL",
                              ("$." + field, value, rid)).rowcount == 1
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
    damaged = [path.read_bytes() for path in receipt_paths]
    rejected = root / "rejected-unconsumed"
    with pytest.raises(ValueError, match=error):
        convert(source, rejected, backend)
    assert not rejected.exists()
    assert [path.read_bytes() for path in receipt_paths] == damaged


def test_cold_sqlite_conversion_rejects_missing_database_and_orphaned_result(tmp_path):
    from contextlib import closing
    import sqlite3

    from loopx.control_plane.collaboration import peer_mailbox
    from scripts.convert_peer_mailbox import convert

    source, output = tmp_path / "snapshot", tmp_path / "converted"
    database = source / peer_mailbox.DATABASE
    database.parent.mkdir(parents=True)
    with pytest.raises(OSError, match="mailbox database is missing"):
        convert(source, output, "sqlite")
    assert not output.exists()

    with closing(sqlite3.connect(database)) as db, db:
        db.executescript(peer_mailbox._SCHEMA)
        db.execute("INSERT INTO results VALUES (?, 'conclusion', ?, ?, ?, '{}', NULL)", ("a" * 64,) * 4)
    with pytest.raises(ValueError, match="SQLite mailbox integrity check failed"):
        convert(source, output, "sqlite")
    assert not output.exists()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT request_id FROM results").fetchall() == [("a" * 64,)]


def test_peer_inbox_indexes_only_verified_completions_and_reopens_on_update(scenario, monkeypatch):
    from contextlib import closing
    import sqlite3

    from loopx.control_plane.collaboration import peer_mailbox
    from loopx.control_plane.collaboration.inbox import acknowledge
    from loopx.control_plane.collaboration.peers import return_result

    root, registry, brief, *_ = scenario
    database = _root(root) / peer_mailbox.DATABASE
    database.parent.mkdir()
    with closing(sqlite3.connect(database)) as db:
        db.executescript(peer_mailbox._SCHEMA)
    rid = request(root, registry, "delivery", "builder", "reviewer", "indexed", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Review the artifact")

    def final_result():
        return return_result(root, "delivery", "reviewer", rid, "Reviewed", registry=registry)

    def interrupt(*_args, **_kwargs):
        raise OSError("interrupted before commit")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(peer_mailbox, "_record_receiver_settlement", interrupt)
        with pytest.raises(OSError, match="interrupted before commit"):
            final_result()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (0,)
    assert [item["request_id"] for item in pending(root, "delivery", "reviewer")["items"]] == [rid]
    assert returns(root, "delivery", "builder")["items"] == []

    final_result()
    assert cli(root, registry, "reviewer", "read")["items"] == []
    (_root(root) / "decisions" / (rid + ".json")).unlink()
    exact = cli(root, registry, "reviewer", "read", "--request-id", rid)["items"][0]
    assert exact["inbox_state"] == "settled" and exact["recorded_decision"] == "adopt"

    return_result(root, "delivery", "reviewer", rid, "More evidence needed", registry=registry,
        update_id="more-review", remaining_work={"summary": "Check the second artifact", "resume_when": "Artifact arrives"})
    reopened = cli(root, registry, "reviewer", "read")["items"]
    assert [item["request_id"] for item in reopened] == [rid]
    assert reopened[0]["remaining_work"]["summary"] == "Check the second artifact"

    return_result(root, "delivery", "reviewer", rid, "Checked both artifacts", registry=registry, update_id="done")
    assert cli(root, registry, "reviewer", "read")["items"] == []
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE results SET body='invalid' WHERE request_id=? AND result_key='conclusion'", (rid,))
    damaged = pending(root, "delivery", "reviewer")["items"]
    assert [item["inbox_state"] for item in damaged] == ["receipt_unavailable"]

    pending_ids = [request(root, registry, "delivery", "builder", "reviewer", f"queued-{n}", brief)["request_id"]
                   for n in range(23)]
    # An earlier File request remains in the same cursor order as indexed peer mail.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DELETE FROM requests WHERE request_id=?", (pending_ids[0],))
    first = cli(root, registry, "reviewer", "read")
    second = cli(root, registry, "reviewer", "read", "--cursor", first["next_cursor"])
    assert [item["request_id"] for item in first["items"] + second["items"]] == sorted([rid, *pending_ids])
    assert not second["has_more"]


@pytest.mark.parametrize("damage", ["result", "consumption", "linked_evidence", "delivery"])
def test_turn_agenda_uses_terminal_sqlite_receipts_and_reopens_for_recovery(scenario, damage, monkeypatch):
    import sqlite3
    from contextlib import closing

    from loopx.capabilities.manager_context import acknowledge
    from loopx.capabilities.manager_context.roundtrip import report
    from loopx.control_plane.collaboration import peer_mailbox
    from loopx.control_plane.collaboration.links import link
    from loopx.control_plane.collaboration.peers import read_turn_peer_returns

    root, registry, brief, *_ = scenario
    document = json.loads(registry.read_text())
    document.update(schema_version="0.1", profile_id="source_session_v1", session_bindings=[],
                    session_receipts=[], lifetime_receipts=[])
    document["goals"][0]["goal_instance_id"] = "ginst_" + "a" * 32
    registry.write_text(json.dumps(document), encoding="utf-8")
    rid = request(root, registry, "delivery", "builder", "reviewer", "agenda-settlement", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Review request", registry=registry)

    def item(agent):
        forced = turn_start_hook(root, registry, "delivery", agent)
        assert forced.producer()["status"] != "unavailable"
        agenda = forced.context_reader()["unfinished_delegations"]
        assert agenda["scan_complete"]
        return next((row for row in agenda["items"] if row["request_id"] == rid), None)

    def publish(text, **kwargs):
        return report(root, "delivery", "reviewer", rid, "conclusion", text, registry=registry, **kwargs)

    def read_token(key, turn):
        page = read_turn_peer_returns(root, registry, "delivery", "builder", turn_instance_id=turn,
                                      caller_goal_ref=None, cursor=None)
        offer, = [row for row in page["items"] if row.get("result_key", "conclusion") == key]
        assert offer["request_id"] == rid
        return offer["read_token"]

    def consume(key, turn, disposition="accepted", *, token=None):
        consume_return(root, "delivery", "builder", rid, registry=registry, result_key=key,
                       turn_instance_id=turn, disposition=disposition, read_token=token or read_token(key, turn))

    publish("Verified review")
    assert item("builder")["step"] == "consume_peer_result"
    turn = "sha256:" + "b" * 64
    consume("conclusion", turn, "deferred")
    assert item("builder")["step"] == "consume_peer_result"
    if damage == "result":
        def fail_agenda_write(*_args, **_kwargs):
            raise OSError("interrupted before agenda commit")

        with monkeypatch.context() as interrupted:
            interrupted.setattr(peer_mailbox, "_record_agenda_settlement", fail_agenda_write)
            with pytest.raises(OSError, match="interrupted before agenda commit"):
                consume("conclusion", turn)
        assert item("builder")["step"] == "consume_peer_result"
    consume("conclusion", turn)
    assert item("builder") is None and item("reviewer") is None
    assert cli(root, registry, "reviewer", "read", "--request-id", rid)["items"][0]["inbox_state"] == "settled"

    update = publish("Another artifact must be checked", update_id="review-update",
                     remaining_work={"summary": "Check the revised artifact", "resume_when": "Artifact arrives"})
    row = item("reviewer")
    assert row["remaining_work"]["summary"] == "Check the revised artifact"
    consume(update["result_key"], "sha256:" + "c" * 64)
    assert item("reviewer")["step"] == "review_request_work"
    final = publish("Checked the revised artifact", update_id="final-update")
    assert item("builder")["step"] == "consume_peer_result"
    consume(final["result_key"], "sha256:" + "d" * 64)
    assert item("builder") is None and item("reviewer") is None

    def bound_attention():
        view = read_inbox(root, registry, "delivery", "reviewer", turn_instance_id="reviewer-main-turn",
                          attention_only=True)
        return next((row for row in view["items"] if row["request_id"] == rid), None)

    with closing(sqlite3.connect(_root(root) / peer_mailbox.DATABASE)) as db:
        assert db.execute("SELECT agenda_settled FROM requests WHERE request_id=?", (rid,)).fetchone() == (1,)
        if damage == "delivery":
            assert bound_attention() is None
            key = final["result_key"]
            original, = db.execute("SELECT delivery FROM results WHERE request_id=? AND result_key=?", (rid, key)).fetchone()
            assert json.loads(original)["status"] == "delivered"
            with db:
                db.execute("UPDATE results SET delivery=? WHERE request_id=? AND result_key=?",
                           (json.dumps({"status": "verification_required", "error": "provider_delivery_unverified"}), rid, key))
            assert db.execute("SELECT agenda_settled FROM requests WHERE request_id=?", (rid,)).fetchone() == (0,)
            observed = bound_attention()
            assert observed["inbox_state"] == "settled"
            assert observed["return_replies"][0]["status"] == "verification_required"
            with db:
                db.execute("UPDATE results SET delivery=? WHERE request_id=? AND result_key=?", (original, rid, key))
            assert bound_attention() is None
            return
        if damage == "linked_evidence":
            from shutil import copytree

            from scripts.convert_peer_mailbox import convert

            # Exercise the cold upgrade from the receiver-only SQLite schema.
            older = root / "receiver-index-only"
            copytree(_root(root), older)
            older_db = older / peer_mailbox.DATABASE
            with closing(sqlite3.connect(older_db)) as old, old:
                old.executescript("""
                    DROP TRIGGER peer_request_reopens_agenda;
                    DROP TRIGGER peer_result_reopens_agenda;
                    DROP INDEX receiver_agenda;
                    DROP INDEX sender_agenda;
                    ALTER TABLE requests DROP COLUMN agenda_settled;
                    ALTER TABLE results DROP COLUMN delivery;
                    PRAGMA user_version=1;
                """)
            upgraded = root / "with-agenda-index"
            assert convert(older, upgraded, "sqlite") == (0, 0)
            with closing(sqlite3.connect(older_db)) as old:
                assert old.execute("PRAGMA user_version").fetchone() == (1,)
            with closing(sqlite3.connect(upgraded / peer_mailbox.DATABASE)) as new:
                assert new.execute("PRAGMA user_version").fetchone() == (3,)
                assert new.execute("SELECT agenda_settled FROM requests WHERE request_id=?", (rid,)).fetchone() == (1,)

            link(root, registry, "delivery", "reviewer", rid, [], ["sha256:" + "e" * 64])
            (_root(root) / "links" / (rid + ".json")).write_text("{broken", encoding="utf-8")
        elif damage == "result":
            with db:
                db.execute("UPDATE results SET body='invalid' WHERE request_id=? AND result_key='conclusion'", (rid,))
        else:
            newer_key = publish("Another checked update", update_id="after-damage")["result_key"]
            newer_turn = "sha256:" + "f" * 64
            token = read_token(newer_key, newer_turn)
            payload, = db.execute(
                "SELECT consumed FROM results WHERE request_id=? AND result_key='conclusion'", (rid,),
            ).fetchone()
            invalid = json.loads(payload) | {"consumed_at": float("inf")}
            with db:
                db.execute("UPDATE results SET consumed=? WHERE request_id=? AND result_key='conclusion'",
                           (json.dumps(invalid), rid))
        assert db.execute("SELECT agenda_settled FROM requests WHERE request_id=?", (rid,)).fetchone() == (0,)
    if damage == "consumption":
        consume(newer_key, newer_turn, token=token)
    assert item("builder")["step"] == "recover_evidence"
    assert item("reviewer")["step"] == "recover_evidence"


def test_peer_consumption_reuses_one_effect_revision(scenario, monkeypatch):
    from loopx.capabilities.manager_context import acknowledge
    from loopx.capabilities.manager_context.roundtrip import report
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.collaboration.peers import read_turn_peer_returns

    root, registry, brief, *_ = scenario
    document = json.loads(registry.read_text())
    document.update(schema_version="0.1", profile_id="source_session_v1", session_bindings=[],
                    session_receipts=[], lifetime_receipts=[])
    document["goals"][0]["goal_instance_id"] = "ginst_" + "a" * 32
    registry.write_text(json.dumps(document), encoding="utf-8")
    rid = request(root, registry, "delivery", "builder", "reviewer", "prepare-runtime", brief)["request_id"]
    acknowledge(root, "delivery", "reviewer", rid, "adopt", "Check the fixture", registry=registry)
    report(root, "delivery", "reviewer", rid, "conclusion", "Verified the fixture", registry=registry)
    turn = "sha256:" + "b" * 64
    turn_returns = read_turn_peer_returns(root, registry, "delivery", "builder", turn_instance_id=turn,
                                          caller_goal_ref=None, cursor=None)
    offered, = turn_returns["items"]
    assert offered["request_id"] == rid
    resolve = effect_runtime._runtime_fingerprint
    resolutions = []

    def count_resolution():
        fingerprint = resolve()
        resolutions.append(fingerprint)
        return fingerprint

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", count_resolution)
    result = consume_return(root, "delivery", "builder", rid, registry=registry, turn_instance_id=turn,
                            disposition="accepted", read_token=offered["read_token"])
    assert result["status"] == "consumed"
    assert len(resolutions) == 1


def test_peer_request_and_read_inbox_share_effect_runtime_request_scope_and_unwind(
    scenario, monkeypatch,
):
    from loopx.control_plane import effect_runtime

    root, registry, brief, _store, _session, _turn, parent = scenario

    fingerprint_calls = 0
    original_fp = effect_runtime._runtime_fingerprint

    def counting_fingerprint() -> str:
        nonlocal fingerprint_calls
        fingerprint_calls += 1
        return original_fp()

    rpc_calls = 0
    original_req = effect_runtime.effect_runtime_request

    def counting_req(method: str, params: dict, **kwargs):
        nonlocal rpc_calls
        rpc_calls += 1
        return original_req(method, params, **kwargs)

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", counting_fingerprint)
    monkeypatch.setattr(effect_runtime, "effect_runtime_request", counting_req)

    sent = request(
        root, registry, "delivery", "builder", "reviewer", "scoped-peer-hop", brief, parent,
    )
    assert sent["ok"] is True
    assert rpc_calls >= 2
    assert fingerprint_calls == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    fingerprint_calls = 0
    rpc_calls = 0
    inbox = read_inbox(root, registry, "delivery", "reviewer", turn_instance_id="turn-scoped-read")
    assert len(inbox["items"]) >= 1
    assert rpc_calls >= 2
    assert fingerprint_calls == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    def failing_req(*_args, **_kwargs):
        raise RuntimeError("synthetic peer failure")

    monkeypatch.setattr(effect_runtime, "effect_runtime_request", failing_req)
    with pytest.raises(RuntimeError, match="synthetic peer failure"):
        request(root, registry, "delivery", "builder", "reviewer", "failing-hop", brief, parent)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    with pytest.raises(RuntimeError, match="synthetic peer failure"):
        read_inbox(root, registry, "delivery", "reviewer", turn_instance_id="turn-scoped-fail")
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

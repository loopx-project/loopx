"""Receiver recovery through real CLI processes and identity-bound MCP stdio."""

import asyncio
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
import subprocess
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from loopx.control_plane.collaboration.inbox import _root, acknowledge
from loopx.control_plane.collaboration.peer_mailbox import DATABASE
from loopx.control_plane.collaboration.peers import read_inbox, request
from loopx.control_plane.content_digest import BARE_SHA256_PATTERN
from loopx.control_plane.goals.activation import GoalActivationState, build_goal_activation
from scripts.convert_peer_mailbox import convert


@pytest.fixture
def inbox(tmp_path):
    registry = tmp_path / "registry.json"
    config = {"goals": [
        {"id": goal, "repo": str(tmp_path),
         "coordination": {"registered_agents": ["sender", "receiver", "other"]}}
        for goal in ("delivery", "another")
    ]}
    registry.write_text(json.dumps(config))
    brief = {
        "schema_version": "collaboration_brief_v0",
        "purpose": "Review the corrected allocation",
        "context": "Proportional rounding was rejected. Reserve two units.",
        "constraints": ["Do not place orders"],
        "inputs": [],
        "acceptance": ["Check the reserve and capacity"],
        "return_requirement": "Return findings and remaining gaps",
    }

    def seed(count):
        return sorted(
            request(tmp_path, registry, "delivery", "sender", "receiver",
                    f"review-{number}", brief)["request_id"]
            for number in range(count)
        )

    return tmp_path, registry, seed, brief


@pytest.fixture(params=["sqlite", "legacy-file"])
def pagination_inbox(inbox, request):
    root, registry, seed_sqlite, brief = inbox

    def seed(count):
        expected = seed_sqlite(count)
        if request.param == "legacy-file":
            owner = _root(root)
            snapshot = owner.rename(owner.with_name("sqlite-snapshot"))
            assert convert(snapshot, owner, "file") == (count, 0)
            assert not (owner / DATABASE).exists()
        return expected

    return root, registry, seed, brief


def entry_path(root, request_id):
    return next((_root(root) / "entries").glob(f"*/{request_id}.json"))


@contextmanager
def without_pending_entry(root, request_id):
    """Hide one delivered fixture entry from both Inbox stores until it arrives."""
    path = entry_path(root, request_id)
    projection = path.read_bytes()
    database = _root(root) / DATABASE
    row = None
    if database.is_file():
        with closing(sqlite3.connect(database)) as db, db:
            row = db.execute("""
                SELECT request_id, sender_scope, operation, receiver_scope, delivered_at, receiver_override, body
                FROM requests WHERE request_id=? AND receiver_scope=?
            """, (request_id, path.parent.name)).fetchone()
            assert row is not None
            assert db.execute("DELETE FROM requests WHERE request_id=?", (request_id,)).rowcount == 1
    path.unlink()
    try:
        yield
    finally:
        if row is not None:
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("""
                    INSERT INTO requests
                        (request_id, sender_scope, operation, receiver_scope, delivered_at, receiver_override, body)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, row)
        path.write_bytes(projection)


def corrupt_pending_entry(root, path, body):
    database = _root(root) / DATABASE
    if database.is_file():
        # Preserve the valid compatibility projection so a fallback would
        # incorrectly pass the read and fail the CLI assertion.
        with closing(sqlite3.connect(database)) as db, db:
            assert db.execute("""
                UPDATE requests SET receiver_override=? WHERE request_id=? AND receiver_scope=?
            """, (body, path.stem, path.parent.name)).rowcount == 1
    else:
        path.write_text(body, encoding="utf-8")


def cli(root, registry, action="read", *args, agent="receiver", goal="delivery", ok=True):
    result = subprocess.run([
        sys.executable, "-m", "loopx.cli",
        "--runtime-root", str(root), "--registry", str(registry),
        "manager-inbox", action, "--goal-id", goal, "--agent-id", agent, *args,
    ], capture_output=True, text=True, timeout=30)
    assert result.returncode == (0 if ok else 1), (result.stdout, result.stderr)
    return json.loads(result.stdout)


def read_ids(root):
    return {
        path.stem
        for path in (root / ".local/manager-context/reads").glob("*.json")
        if BARE_SHA256_PATTERN.fullmatch(path.stem)
    }


def ids(page):
    return [row["request_id"] for row in page["items"]]


def test_cli_recovers_later_context_without_concluding_deferred_requests(inbox):
    root, registry, seed, brief = inbox
    expected = seed(45)
    for request_id in expected[:20]:
        acknowledge(root, "delivery", "receiver", request_id, "defer", "Await input.")
    first = cli(root, registry)
    assert ids(first) == expected[:20] and first["has_more"]
    assert all(row["receiver_decision_recorded"] for row in first["items"])
    assert read_ids(root) == set(expected[:20])
    assert first.get("next_cursor"), "pending request 21 has no recovery cursor"

    second_started = datetime.now(timezone.utc)
    second = cli(root, registry, "read", "--cursor", first["next_cursor"])
    second_finished = datetime.now(timezone.utc)
    assert ids(second) == expected[20:40] and second["has_more"]
    assert second["items"][0]["brief"] == brief
    assert read_ids(root) == set(expected[:40])
    # Every CLI invocation starts a fresh process; replay never consumes a page.
    replay_started = datetime.now(timezone.utc)
    replay = cli(root, registry, "read", "--cursor", first["next_cursor"])
    replay_finished = datetime.now(timezone.utc)
    stable_pages = []
    for page, started, finished in (
        (second, second_started, second_finished),
        (replay, replay_started, replay_finished),
    ):
        agenda = dict(page["unfinished_delegations"])
        observed_at = datetime.fromisoformat(agenda.pop("observed_at"))
        assert started <= observed_at <= finished, "Each agenda observes the current read"
        stable_pages.append({**page, "unfinished_delegations": agenda})
    # The agenda is freshly observed; every request, cursor and authority field
    # still has to match. Replaying the page must not consume its requests.
    assert stable_pages[0] == stable_pages[1]
    third = cli(root, registry, "read", "--cursor", second["next_cursor"])
    assert ids(third) == expected[40:]
    assert not third["has_more"] and third["next_cursor"] is None
    assert read_ids(root) == set(expected)

    chosen = expected[20]
    cli(root, registry, "acknowledge", "--request-id", chosen,
        "--decision", "adopt", "--reason", "Check the corrected reserve.")
    cli(root, registry, "report", "--request-id", chosen,
        "--reply-text", "Reserve check passed; capacity remains unverified.")
    returned = cli(root, registry, "read", agent="sender")["peer_returns"]["items"]
    assert [(row["request_id"], row["text"]) for row in returned] == [
        (chosen, "Reserve check passed; capacity remains unverified.")]
    read_inbox(root, registry, "delivery", "sender", turn_instance_id="turn-page")
    cli(root, registry, "acknowledge-return", "--request-id", chosen,
        "--turn-instance-id", "turn-page", "--disposition", "accepted", agent="sender")
    assert "peer_returns" not in cli(root, registry, agent="sender")
    assert ids(cli(root, registry)) == expected[:20]
    assert chosen not in ids(cli(root, registry, "read", "--cursor", first["next_cursor"]))

    # Neither a removed anchor nor completed earlier rows shifts the continuation.
    with without_pending_entry(root, expected[19]):
        cli(root, registry, "report", "--request-id", expected[0], "--reply-text", "Still blocked.")
        resumed = cli(root, registry, "read", "--cursor", first["next_cursor"])
    assert ids(resumed) == expected[21:41]


@pytest.mark.parametrize("count", [0, 20, 21])
def test_cli_page_boundaries(inbox, count):
    root, registry, seed, _ = inbox
    expected = seed(count)
    page = cli(root, registry)
    assert ids(page) == expected[:20]
    assert page["has_more"] is (count > 20)
    assert bool(page["next_cursor"]) is (count > 20)
    assert read_ids(root) == set(expected[:20])


@pytest.mark.parametrize("backend", ["sqlite", "legacy-file"])
def test_attention_incoming_continuation_does_not_redeliver_peer_returns(inbox, backend):
    root, registry, seed, brief = inbox
    incoming = seed(21)
    outgoing = request(root, registry, "delivery", "receiver", "sender", "return-for-receiver", brief)
    result_id = outgoing["request_id"]
    cli(root, registry, "acknowledge", "--request-id", result_id,
        "--decision", "adopt", "--reason", "Check recovery parity.", agent="sender")
    text = "Verified recovery parity across the declared cases. " * 40
    cli(root, registry, "report", "--request-id", result_id, "--reply-text", text, agent="sender")
    if backend == "legacy-file":
        owner = _root(root)
        snapshot = owner.rename(owner.with_name("sqlite-snapshot"))
        assert convert(snapshot, owner, "file") == (22, 1)
        assert not (owner / DATABASE).exists()
    opening = cli(root, registry, "read", "--attention-only")
    assert ids(opening) == incoming[:20]
    assert [(row["request_id"], row["text"]) for row in opening["peer_returns"]["items"]] == [
        (result_id, text.strip()),
    ]
    pending_cursor = opening["next_cursor"]
    continued = cli(root, registry, "read", "--attention-only", "--cursor", pending_cursor)
    assert ids(continued) == incoming[20:]
    assert "peer_returns" not in continued
    sent_page = cli(root, registry, "read", "--attention-only", "--cursor", continued["next_cursor"])
    assert [row["request_id"] for row in sent_page["open_request_summaries"]] == [result_id]
    assert "peer_returns" not in sent_page

    unfiltered = cli(root, registry)
    unfiltered_continuation = cli(root, registry, "read", "--cursor", unfiltered["next_cursor"])
    assert unfiltered_continuation["peer_returns"] == unfiltered["peer_returns"]

    def bound_read(cursor=None):
        return read_inbox(root, registry, "delivery", "receiver", cursor=cursor,
                          turn_instance_id="attention-page-turn", attention_only=True)

    returned, = bound_read()["peer_returns"]["items"]
    assert returned["request_id"] == result_id
    assert "--turn-instance-id attention-page-turn" in returned["acknowledge_command"]
    delivery_receipt = _root(root) / "replies" / result_id / "conclusion.delivery.json"
    recorded_delivery = delivery_receipt.read_bytes()
    assert "peer_returns" not in bound_read(pending_cursor)
    assert delivery_receipt.read_bytes() == recorded_delivery
    assert bound_read()["peer_returns"]["items"] == [returned]
    consumed = cli(root, registry, "acknowledge-return", "--request-id", result_id,
        "--turn-instance-id", "attention-page-turn", "--disposition", "accepted")
    assert consumed["status"] == "consumed"
    assert "peer_returns" not in cli(root, registry, "read", "--attention-only")


def test_cli_resumes_cursor_issued_before_exact_goal_scoping(inbox):
    root, registry, seed, _ = inbox
    expected = seed(45)
    legacy_scope = hashlib.sha256(
        json.dumps(
            [
                "pending_requests_v1",
                str(root.resolve()),
                "delivery",
                "receiver",
            ],
            ensure_ascii=False,
            sort_keys=True,
        ).encode()
    ).hexdigest()
    cursor = f"1:{legacy_scope}:{expected[19]}"

    resumed = cli(root, registry, "read", "--cursor", cursor)

    assert ids(resumed) == expected[20:40]
    assert resumed["has_more"]


def test_cli_rejects_wrong_scope_and_malformed_cursors_before_receipts(inbox):
    root, registry, seed, _ = inbox
    expected = seed(21)
    cursor = cli(root, registry)["next_cursor"]
    for token in ("", "../entry", "2:" + "a" * 64 + ":" + "b" * 64, cursor + "x"):
        result = cli(root, registry, "read", "--cursor", token, ok=False)
        assert "cursor" in result["error"]
    for overrides in ({"agent": "other"}, {"goal": "another"}):
        assert "scope" in cli(root, registry, "read", "--cursor", cursor,
                              ok=False, **overrides)["error"]
    other_root = root / "other-runtime"
    assert "scope" in cli(other_root, registry, "read", "--cursor", cursor, ok=False)["error"]
    assert not other_root.exists()
    assert "read" in cli(root, registry, "status", "--cursor", cursor, ok=False)["error"]
    assert read_ids(root) == set(expected[:20])


def test_new_arrivals_before_cursor_are_found_by_fresh_scan(pagination_inbox):
    root, registry, seed, _ = pagination_inbox
    expected = seed(45)
    with without_pending_entry(root, expected[0]):
        first = cli(root, registry)
        assert ids(first) == expected[1:21]
    second = cli(root, registry, "read", "--cursor", first["next_cursor"])
    assert ids(second) == expected[21:41]
    assert expected[0] in ids(cli(root, registry))


def test_receipt_batch_lookahead_cannot_make_a_later_page_block_the_current_page(pagination_inbox):
    root, registry, seed, _ = pagination_inbox
    expected = seed(45)
    corrupt_pending_entry(root, entry_path(root, expected[25]), "{damaged")
    first = cli(root, registry)
    assert ids(first) == expected[:20] and first["has_more"]
    assert not cli(root, registry, "read", "--cursor", first["next_cursor"], ok=False)["ok"]
    assert read_ids(root) == set(expected[:20])


@pytest.mark.parametrize("damage", ["directory", "identity", "schema"])
def test_unreadable_or_conflicting_entries_fail_without_read_receipts(pagination_inbox, damage):
    root, registry, seed, _ = pagination_inbox
    expected = seed(1)
    entry = entry_path(root, expected[0])
    if damage == "directory":
        folder = entry.parent
        entry.unlink()
        folder.rmdir()
        folder.write_text("not a directory")
    else:
        row = json.loads(entry.read_text())
        row["request_id" if damage == "identity" else "schema_version"] = "invalid"
        corrupt_pending_entry(root, entry, json.dumps(row))
    assert not cli(root, registry, ok=False)["ok"]
    assert read_ids(root) == set()


def test_mcp_continuation_survives_restart_and_rechecks_registration(inbox):
    root, registry, seed, brief = inbox
    expected = seed(45)
    params = StdioServerParameters(command=sys.executable, args=[
        "-m", "loopx.collaboration_mcp", "--runtime-root", str(root),
        "--registry", str(registry), "--goal-id", "delivery",
        "--agent-id", "receiver", "--workspace", str(root),
    ])

    async def exercise():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            read_tool = next(tool for tool in tools.tools if tool.name == "read_context")
            assert set(read_tool.inputSchema["properties"]) == {"cursor"}
            result = await session.call_tool("read_context", {})
            assert not result.isError
            first = json.loads(result.content[0].text)
            assert ids(first) == expected[:20]
            assert read_ids(root) == set(expected[:20])
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("read_context", {"cursor": first["next_cursor"]})
            assert not result.isError
            second = json.loads(result.content[0].text)
            assert ids(second) == expected[20:40]
            assert second["items"][0]["brief"] == brief
            assert read_ids(root) == set(expected[:40])
            result = await session.call_tool("read_context", {"cursor": "../invalid"})
            assert result.isError
            # Revocation affects the same running server and an otherwise valid cursor.
            config = json.loads(registry.read_text())
            config["goals"][0]["coordination"]["registered_agents"] = ["sender"]
            registry.write_text(json.dumps(config))
            result = await session.call_tool("read_context", {"cursor": second["next_cursor"]})
            assert result.isError
            assert read_ids(root) == set(expected[:40])
            config["goals"][0]["coordination"]["registered_agents"].append("receiver")
            config["goals"][0]["activation"] = build_goal_activation(
                state=GoalActivationState.STOPPED,
                updated_at="2026-11-01T00:00:00Z",
                reason="Owner stopped the fixture Goal.",
            )
            registry.write_text(json.dumps(config))
            result = await session.call_tool("read_context", {"cursor": second["next_cursor"]})
            assert not result.isError
            third = json.loads(result.content[0].text)
            assert ids(third) == expected[40:]
            assert third["next_cursor"] is None

    asyncio.run(exercise())

"""Receiver recovery through real CLI processes and identity-bound MCP stdio."""

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from loopx.control_plane.collaboration.inbox import acknowledge
from loopx.control_plane.collaboration.peer_mailbox import DATABASE
from loopx.control_plane.collaboration.peers import read_inbox, request
from loopx.control_plane.content_digest import BARE_SHA256_PATTERN
from loopx.control_plane.goals.activation import GoalActivationState, build_goal_activation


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


def export_legacy_inbox(root, count):
    from scripts.convert_peer_mailbox import convert

    inbox_root = root / ".local/manager-context"
    original = inbox_root.with_name("sqlite-mailbox")
    inbox_root.rename(original)
    assert convert(original, inbox_root, "file") == (count, 0)


@pytest.fixture(params=["file", "sqlite"])
def inbox_storage(inbox, request):
    root, registry, seed, _ = inbox
    storage = request.param

    def seed_storage(count):
        expected = seed(count)
        if storage == "file":
            export_legacy_inbox(root, count=len(expected))
        return expected

    return root, registry, seed_storage, storage


def damage_request_body(root, entry, storage, body):
    if storage == "file":
        entry.write_text(body)
    else:
        database = root / ".local/manager-context" / DATABASE
        with closing(sqlite3.connect(database)) as db, db:
            assert db.execute("UPDATE requests SET body=? WHERE request_id=?", (body, entry.stem)).rowcount == 1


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
    anchor = next((root / ".local/manager-context/entries").glob(f"*/{expected[19]}.json"))
    anchor.unlink()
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


def test_new_arrivals_before_cursor_are_found_by_fresh_scan(inbox):
    root, registry, seed, _ = inbox
    expected = seed(45)
    export_legacy_inbox(root, count=len(expected))
    entry = next((root / ".local/manager-context/entries").glob(f"*/{expected[0]}.json"))
    original = entry.read_bytes()
    entry.unlink()
    first = cli(root, registry)
    assert ids(first) == expected[1:21]
    entry.write_bytes(original)
    second = cli(root, registry, "read", "--cursor", first["next_cursor"])
    assert ids(second) == expected[21:41]
    assert expected[0] in ids(cli(root, registry))


def test_receipt_batch_lookahead_cannot_make_a_later_page_block_the_current_page(inbox_storage):
    root, registry, seed, storage = inbox_storage
    expected = seed(45)
    entry = next((root / ".local/manager-context/entries").glob(f"*/{expected[25]}.json"))
    damage_request_body(root, entry, storage, "{damaged")
    first = cli(root, registry)
    assert ids(first) == expected[:20] and first["has_more"]
    assert not cli(root, registry, "read", "--cursor", first["next_cursor"], ok=False)["ok"]
    assert read_ids(root) == set(expected[:20])


@pytest.mark.parametrize("damage", ["directory", "identity", "schema"])
def test_unreadable_or_conflicting_entries_fail_without_read_receipts(inbox_storage, damage):
    root, registry, seed, storage = inbox_storage
    expected = seed(1)
    entry = next((root / ".local/manager-context/entries").glob(f"*/{expected[0]}.json"))
    if damage == "directory":
        folder = entry.parent
        entry.unlink()
        folder.rmdir()
        folder.write_text("not a directory")
    else:
        row = json.loads(entry.read_text())
        row["request_id" if damage == "identity" else "schema_version"] = "invalid"
        damage_request_body(root, entry, storage, json.dumps(row))
    assert not cli(root, registry, ok=False)["ok"]
    assert read_ids(root) == set()


def test_mcp_continuation_survives_restart_and_rechecks_registration(inbox, inbox_storage):
    root, registry, seed, _ = inbox_storage
    _, _, _, brief = inbox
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
            result = await session.call_tool("read_context", {})
            assert not result.isError
            first = json.loads(result.content[0].text)
            assert ids(first) == expected[:20]
            assert read_ids(root) == set(expected[:20])
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            resumed_id = expected[-1]
            result = await session.call_tool("read_context", {"request_id": resumed_id})
            assert not result.isError
            resumed = json.loads(result.content[0].text)
            assert ids(resumed) == [resumed_id]
            assert resumed["items"][0]["brief"] == brief and resumed["next_cursor"] is None
            assert read_ids(root) == set(expected[:20]) | {resumed_id}
            assert set(read_tool.inputSchema["properties"]) == {"cursor", "request_id"}
            ambiguous = await session.call_tool("read_context", {
                "request_id": expected[25], "cursor": first["next_cursor"],
            })
            assert ambiguous.isError and "cursor" in ambiguous.content[0].text
            assert read_ids(root) == set(expected[:20]) | {resumed_id}
            result = await session.call_tool("read_context", {"cursor": first["next_cursor"]})
            assert not result.isError
            second = json.loads(result.content[0].text)
            assert ids(second) == expected[20:40]
            assert second["items"][0]["brief"] == brief
            assert read_ids(root) == set(expected[:40]) | {resumed_id}
            result = await session.call_tool("read_context", {"cursor": "../invalid"})
            assert result.isError
            # Revocation affects the same running server and an otherwise valid cursor.
            config = json.loads(registry.read_text())
            config["goals"][0]["coordination"]["registered_agents"] = ["sender"]
            registry.write_text(json.dumps(config))
            result = await session.call_tool("read_context", {"cursor": second["next_cursor"]})
            assert result.isError
            result = await session.call_tool("read_context", {"request_id": expected[40]})
            assert result.isError
            assert read_ids(root) == set(expected[:40]) | {resumed_id}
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

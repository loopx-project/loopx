"""Receiver recovery through real CLI processes and identity-bound MCP stdio."""

import asyncio
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import shlex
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
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime


@pytest.fixture(scope="module", autouse=True)
def _shared_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "inbox-pagination-sqlite"):
        yield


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


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_bound_attention_cli_keeps_peer_results_on_their_own_cursor(tmp_path, monkeypatch, provider):
    from loopx.control_plane.collaboration.peers import return_result
    from loopx.control_plane.turn_driver.codex_context import codex_context_hook
    from loopx.thread_agent_binding import bind_thread_agent_in_registry
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture
    from tests.control_plane.codex_checkpoint_fixture import selected_context_values
    from tests.control_plane.test_quota_settlement_cli import AGENT_ID, GOAL_ID, TODO_ID, _run_cli, _write_fixture

    project, root, registry = _write_fixture(tmp_path)
    config = json.loads(registry.read_bytes())
    goal, = config["goals"]
    goal["coordination"]["registered_agents"].append("reviewer")
    registry.write_text(json.dumps(config))
    initialize_canonical_source_fixture(root, GOAL_ID, state_path=project / goal["state_file"],
                                        provider=provider, handoff_mode="hard_lease")
    session = "inbox-pagination-session"
    bind_thread_agent_in_registry(registry_path=registry, goal_id=GOAL_ID, agent_id=AGENT_ID,
                                  host_surface="codex-app", thread_id=session, execute=True)
    brief = {"schema_version": "collaboration_brief_v0", "purpose": "Review allocation",
             "context": "Reserve two units.", "constraints": [], "inputs": [],
             "acceptance": ["Check the reserve"], "return_requirement": "Return verified findings"}
    incoming = sorted(request(root, registry, GOAL_ID, "reviewer", AGENT_ID, f"incoming-{n}", brief)["request_id"]
                      for n in range(45))
    original = request(root, registry, GOAL_ID, AGENT_ID, "reviewer", "outgoing", brief)["request_id"]
    acknowledge(root, GOAL_ID, "reviewer", original, "adopt", "Review the artifact.", registry=registry)
    expected_returns = {}
    for n in range(23):
        text = f"Finding {n} has verified evidence (证据)."
        result = return_result(root, GOAL_ID, "reviewer", original, text, registry=registry,
                               update_id=f"finding-{n}" if n else None)
        expected_returns[result.get("result_key", "conclusion")] = text
    if provider == "file":
        owner = _root(root)
        snapshot = owner.rename(owner.with_name("sqlite-snapshot"))
        assert convert(snapshot, owner, "file") == (46, 23)
        assert not (owner / DATABASE).exists()
    else:
        assert (_root(root) / DATABASE).is_file()

    monkeypatch.chdir(project)
    monkeypatch.setenv("CODEX_THREAD_ID", session)
    context = tmp_path / "native-context"
    captures = tmp_path / "captures"
    context.mkdir(mode=0o700)
    captures.mkdir()
    codex_context_hook(str(context), {"session_id": session, "cwd": str(project),
                                     "hook_event_name": "SessionStart", "source": "startup"})
    turn = "inbox-pagination-turn"
    assert _run_cli(registry, root, "todo", "claim", "--goal-id", GOAL_ID,
                    "--todo-id", TODO_ID, "--agent-id", AGENT_ID, "--claimed-by", AGENT_ID, cwd=project)[0] == 0
    code, guard = _run_cli(registry, root, "quota", "should-run", "--codex-app", "--goal-id", GOAL_ID,
                           "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", turn,
                           "--context-delivery", "on", "--codex-context-dir", str(context),
                           "--decision-output-root", str(captures), cwd=project)
    assert code == 0 and guard["ok"], (guard.get("reason"), guard.get("error"))

    def run_native_command(argv, *, ok=True):
        result = subprocess.run(argv, cwd=project, capture_output=True, text=True, timeout=60)
        assert result.returncode == (0 if ok else 1), (result.stdout, result.stderr)
        return json.loads(result.stdout)

    command = guard["first_read_command"]
    content = []
    while command:
        page = run_native_command(shlex.split(command))
        content.append(page["content"])
        command = None if page["eof"] else page["next_command"]
    opening = selected_context_values("".join(content))
    required_reads = opening["/interaction_contract/agent_channel/required_reads"]
    inbox = next(item for item in required_reads if item["kind"] == "operator_inbox")
    inbox_argv = shlex.split(inbox["command"])
    turn_index = inbox_argv.index("--turn-instance-id") + 1
    assert inbox_argv[turn_index] == turn
    inbox_argv[inbox_argv.index("--format") + 1] = "json"

    def read(*arguments, ok=True, turn_id=turn):
        argv = inbox_argv.copy()
        argv[turn_index] = turn_id
        return run_native_command([*argv, *arguments], ok=ok)

    first = read()
    peer = first["peer_returns"]
    assert len(peer["items"]) == 20 and peer["has_more"]
    assert peer["next_cursor"] and first["next_cursor"] != peer["next_cursor"]
    second = read("--cursor", first["next_cursor"])
    third = read("--cursor", second["next_cursor"])
    assert [ids(page) for page in (first, second, third)] == [incoming[:20], incoming[20:40], incoming[40:]]
    assert read_ids(root) == set(incoming)
    for page in (second, third):
        assert "peer_returns" not in page.keys(), "the incoming continuation repeats the independent return page"

    assert "cursor" in read("--cursor", first["next_cursor"] + "x", ok=False)["error"]
    wrong_turn = read("--cursor", peer["next_cursor"], turn_id="different-turn", ok=False)
    assert "cursor scope mismatch" in wrong_turn["error"]
    tail = read("--cursor", peer["next_cursor"])
    assert not tail["items"] and "unfinished_delegations" not in tail
    assert len(tail["peer_returns"]["items"]) == 3 and not tail["peer_returns"]["has_more"]
    tail_items = tail["peer_returns"]["items"]
    delivered = peer["items"] + tail_items
    assert {row.get("result_key", "conclusion"): row["text"] for row in delivered} == expected_returns
    assert all(row["request_id"] == original and "--turn-instance-id" in row["acknowledge_command"]
               for row in delivered)
    assert all(row.get("read_token") for row in tail_items)
    latest = tail_items[-1]
    result = cli(root, registry, "acknowledge-return", "--request-id", original,
                 "--result-key", latest["result_key"], "--read-token", latest["read_token"],
                 "--turn-instance-id", turn, "--disposition", "accepted", agent=AGENT_ID, goal=GOAL_ID)
    assert result["status"] == "consumed"
    assert {row["result_key"] for row in read("--cursor", peer["next_cursor"])["peer_returns"]["items"]} == {
        row["result_key"] for row in tail_items[:-1]
    }

    unbound = read(turn_id="different-turn")
    unbound_peer = unbound["peer_returns"]
    assert len(unbound_peer["items"]) == 20 and unbound_peer["has_more"]
    unbound_next = read("--cursor", unbound["next_cursor"], turn_id="different-turn")
    assert ids(unbound_next) == incoming[20:40] and "peer_returns" not in unbound_next
    unbound_tail = read("--cursor", unbound_peer["next_cursor"], turn_id="different-turn")
    assert unbound_tail["items"] == [] and not unbound_tail["peer_returns"]["has_more"]
    unbound_returns = unbound_peer["items"] + unbound_tail["peer_returns"]["items"]
    assert {row.get("result_key", "conclusion"): row["text"] for row in unbound_returns} == {
        key: text for key, text in expected_returns.items() if key != latest["result_key"]
    }
    assert all("read_token" not in row and "acknowledge_command" not in row for row in unbound_returns)

    adopted = incoming[0]
    original_message = first["items"][0]["message"]
    acknowledge(root, GOAL_ID, AGENT_ID, adopted, "adopt", "Check the reserve.", registry=registry)
    bound = read()
    assert adopted not in ids(bound)
    summary = next(row for row in bound["open_request_summaries"] if row["request_id"] == adopted)
    assert summary["step"] == "review_request_work" and "message" not in summary
    exact = cli(root, registry, "read", "--request-id", adopted, "--turn-instance-id", turn,
                agent=AGENT_ID, goal=GOAL_ID)
    assert ids(exact) == [adopted] and exact["items"][0]["message"] == original_message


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


def test_attention_incoming_cursor_reads_live_request_without_repeating_the_agenda(pagination_inbox):
    root, registry, seed, brief = pagination_inbox
    expected = seed(21)
    first = cli(root, registry, "read", "--attention-only")
    assert ids(first) == expected[:20]
    assert first["unfinished_delegations"]["incoming_count"] == 21
    assert first["next_cursor"]
    assert read_ids(root) == set(expected[:20])

    later_id = expected[-1]
    acknowledge(root, "delivery", "receiver", later_id, "defer", "Wait for current evidence.")
    later = cli(root, registry, "read", "--attention-only", "--cursor", first["next_cursor"])
    assert ids(later) == [later_id]
    item, = later["items"]
    assert item["brief"] == brief
    assert item["recorded_decision"] == "defer"
    assert item["receiver_followthrough"]
    assert "unfinished_delegations" not in later
    assert "Restart without a cursor for a fresh agenda" in later["instruction"]
    assert read_ids(root) == set(expected)

    # Each fresh opening still reads current agenda coverage.
    with without_pending_entry(root, later_id):
        reopened = cli(root, registry, "read", "--attention-only")
        assert reopened["unfinished_delegations"]["incoming_count"] == 20
    reopened = cli(root, registry, "read", "--attention-only")
    assert reopened["unfinished_delegations"]["incoming_count"] == 21
    normal = cli(root, registry)
    normal_next = cli(root, registry, "read", "--cursor", normal["next_cursor"])
    assert normal_next["unfinished_delegations"]["incoming_count"] == 21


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


def test_mcp_continuation_survives_restart_and_rechecks_registration(pagination_inbox):
    root, registry, seed, brief = pagination_inbox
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

"""The local producer of `peer_agent_directory_v0` is bounded and non-mutating."""

from __future__ import annotations

import contextlib
import io
import json

import pytest

from loopx.cli import main as cli_main
from loopx.cli_commands.agent_directory import render_agent_directory
from loopx.control_plane.agents.management_projection import (
    build_agent_management_projection,
    projected_agent_goals,
    registered_agent_ids,
)
from loopx.control_plane.agents.directory import (
    GAP_AUDIENCE_NOT_AUTHORIZED,
    LIMITATION_CALLER_IDENTITY_NOT_SUPPLIED,
    LIMITATION_LEASE_STATE_NOT_PROJECTED,
    LIMITATION_PRESENCE_PROVIDER_UNAVAILABLE,
    LIMITATION_ROUTE_CANDIDATE_WITHHELD,
    LIMITATION_ROWS_TRUNCATED,
    MAX_DIRECTORY_ROWS,
    MAX_ROUTE_CANDIDATES,
    PEER_AGENT_DIRECTORY_SCHEMA_VERSION,
    build_peer_agent_directory,
)
from loopx.control_plane.runtime.public_safety import (
    validate_public_safe_value,
)


GOAL_ID = "peer-directory-fixture"
WORKING_AGENT = "agent-working"
IDLE_AGENT = "agent-idle"
STALE_AGENT = "agent-stale"
SUSPECTED_STALE_AT = "2020-01-01T00:00:00+08:00"


def _status_payload(agent_ids: list[str] | None = None) -> dict[str, object]:
    registered = agent_ids or [WORKING_AGENT, IDLE_AGENT, STALE_AGENT]
    return {
        "goal_filter": GOAL_ID,
        "run_history": {
            "goals": [
                {
                    "id": GOAL_ID,
                    "coordination": {"registered_agents": registered},
                }
            ]
        },
        "todo_index": {
            "items": [
                {
                    "role": "agent",
                    "todo_id": "todo_directory_blocked",
                    "goal_id": GOAL_ID,
                    "status": "blocked",
                    "priority": "P1",
                    "task_class": "advancement_task",
                    "action_kind": "implement",
                    "claimed_by": WORKING_AGENT,
                    "updated_at": SUSPECTED_STALE_AT,
                    "text": "Finish the bounded directory producer.",
                },
                {
                    "role": "agent",
                    "todo_id": "todo_directory_open",
                    "goal_id": GOAL_ID,
                    "status": "open",
                    "priority": "P2",
                    "task_class": "advancement_task",
                    "action_kind": "validate",
                    "claimed_by": STALE_AGENT,
                    "updated_at": SUSPECTED_STALE_AT,
                    "text": "Validate the directory packet against the contract.",
                },
            ]
        },
    }


def _rows_by_agent(packet: dict[str, object]) -> dict[str, dict[str, object]]:
    return {str(row["agent_id"]): row for row in packet["rows"]}  # type: ignore[index]


def _payload_with_published_evidence(agent_ids: list[str]) -> dict[str, object]:
    """A payload whose capped projection published lane/lease evidence rows."""

    payload = _status_payload(agent_ids)
    order = sorted(set(agent_ids) | {WORKING_AGENT, STALE_AGENT})
    payload["agent_management_projection"] = {
        "agents": [
            {
                "agent_id": agent_id,
                "execution": {"lane": "live", "lease": {"status": "active"}},
            }
            for agent_id in order[:MAX_DIRECTORY_ROWS]
        ],
        "source_summary": {"execution_facts_collected": True},
    }
    return payload


def test_directory_reports_registered_agents_without_inventing_presence() -> None:
    packet = build_peer_agent_directory(_status_payload(), caller_agent_id=WORKING_AGENT)

    assert packet["schema_version"] == PEER_AGENT_DIRECTORY_SCHEMA_VERSION
    assert packet["goal_id"] == GOAL_ID
    assert packet["scope"]["caller_membership"] == "registered_agent"  # type: ignore[index]
    assert packet["scope"]["gaps"] == []  # type: ignore[index]

    rows = _rows_by_agent(packet)
    assert set(rows) == {WORKING_AGENT, IDLE_AGENT, STALE_AGENT}
    # An Agent with no projected work still gets a row: identity is the registry's,
    # not the work item's.
    assert rows[IDLE_AGENT]["work"] is None
    working = rows[WORKING_AGENT]["work"]
    assert working["todo_id"] == "todo_directory_blocked"
    assert working["todo_status"] == "blocked"
    assert working["claimed"] is True
    assert working["claimed_by"] == WORKING_AGENT
    assert working["claim_age_state"] == "suspected_stale"
    # No provider is registered, so the packet names the gap instead of implying
    # that a registered Agent is running or stopped.
    assert "presence" not in rows[WORKING_AGENT]
    assert packet["presence_coverage"]["state"] == "unavailable"  # type: ignore[index]
    assert LIMITATION_PRESENCE_PROVIDER_UNAVAILABLE in packet["limitations"]  # type: ignore[operator]
    assert LIMITATION_LEASE_STATE_NOT_PROJECTED in packet["limitations"]  # type: ignore[operator]
    # Observation and delivery grant nothing.
    assert packet["authority"]["writes"] is False  # type: ignore[index]
    assert packet["authority"]["observation_grants"] == []  # type: ignore[index]


def test_rollup_orders_typed_attention_and_assigns_nothing() -> None:
    packet = build_peer_agent_directory(_status_payload())

    rollup = packet["rollup"]
    assert rollup["basis"] == "typed_work_state_only"
    assert rollup["assigns_work"] is False
    assert rollup["needs_decision"] == [WORKING_AGENT]
    # Row order is the projection's; the rollup adds no ranking of its own.
    assert set(rollup["stale_claims"]) == {WORKING_AGENT, STALE_AGENT}
    assert rollup["without_claim"] == [IDLE_AGENT]
    assert rollup["counts"] == {
        "needs_decision": 1,
        "stale_claims": 2,
        "without_claim": 1,
    }


def test_unregistered_caller_gets_a_scope_gap_instead_of_rows() -> None:
    packet = build_peer_agent_directory(_status_payload(), caller_agent_id="agent-outsider")

    assert packet["rows"] == []
    assert packet["row_count"] == 0
    gaps = packet["scope"]["gaps"]  # type: ignore[index]
    assert [gap["kind"] for gap in gaps] == [GAP_AUDIENCE_NOT_AUTHORIZED]
    assert gaps[0]["caller_agent_id"] == "agent-outsider"


def test_missing_caller_identity_is_declared_not_invented() -> None:
    packet = build_peer_agent_directory(_status_payload())

    assert packet["scope"]["caller_agent_id"] is None  # type: ignore[index]
    assert packet["scope"]["caller_membership"] == "local_surface"  # type: ignore[index]
    assert LIMITATION_CALLER_IDENTITY_NOT_SUPPLIED in packet["limitations"]  # type: ignore[operator]
    assert packet["row_count"] == 3


def test_truncated_directory_declares_the_rows_it_omitted() -> None:
    registered = [f"agent-{index:02d}" for index in range(MAX_DIRECTORY_ROWS + 2)]

    packet = build_peer_agent_directory(_status_payload(registered))

    # The fixture's Todo claimants are not registered Agents of this Goal, so
    # they are published as diagnostic rows and never join the registered total.
    assert packet["registered_agent_count"] == len(registered)
    assert packet["diagnostic_agent_count"] == 2
    assert packet["row_count"] == MAX_DIRECTORY_ROWS
    assert (
        packet["row_count"] + packet["omitted_row_count"]
        == packet["registered_agent_count"] + packet["diagnostic_agent_count"]
    )
    assert packet["omitted_row_count"] > 0
    assert LIMITATION_ROWS_TRUNCATED in packet["limitations"]  # type: ignore[operator]


def test_projection_pages_past_its_display_cap_and_reports_the_page_span() -> None:
    """The cap bounds the published rows, never the registry a caller may read."""

    registered = [f"agent-{index:02d}" for index in range(MAX_DIRECTORY_ROWS + 4)]
    payload = _status_payload(registered)
    expected_order = sorted(set(registered) | {WORKING_AGENT, STALE_AGENT})
    cursor = expected_order[MAX_DIRECTORY_ROWS - 1]

    full = build_agent_management_projection(payload)
    assert len(full["agents"]) == MAX_DIRECTORY_ROWS
    # Registration is what scope questions read; only the rows are capped.
    assert registered_agent_ids(payload) == set(registered)
    assert "selected_agent_count" not in full["source_summary"]

    page = build_agent_management_projection(payload, after_agent_id=cursor)
    assert [row["agent_id"] for row in page["agents"]] == expected_order[MAX_DIRECTORY_ROWS:]
    assert page["source_summary"]["selected_agent_count"] == (
        len(expected_order) - MAX_DIRECTORY_ROWS
    )
    # Whole-Goal counts: paging moves neither the registrations nor the
    # diagnostic rows the projection carries beside them.
    assert page["source_summary"]["registered_agent_count"] == len(registered)
    assert page["source_summary"]["diagnostic_agent_count"] == 2


def test_capped_directory_completes_by_following_next_cursor() -> None:
    registered = [
        *[f"agent-{index:02d}" for index in range(MAX_DIRECTORY_ROWS + 4)],
        WORKING_AGENT,
        STALE_AGENT,
    ]
    payload = _status_payload(registered)
    expected_order = sorted(set(registered) | {WORKING_AGENT, STALE_AGENT})

    first = build_peer_agent_directory(payload, caller_agent_id=WORKING_AGENT)
    first_ids = [row["agent_id"] for row in first["rows"]]
    assert first_ids == expected_order[:MAX_DIRECTORY_ROWS]
    assert first["cursor"] is None
    assert first["next_cursor"] == expected_order[MAX_DIRECTORY_ROWS - 1]
    assert (
        first["row_count"] + first["omitted_row_count"]
        == first["registered_agent_count"]
    )

    second = build_peer_agent_directory(
        payload, caller_agent_id=WORKING_AGENT, cursor=first["next_cursor"]
    )
    second_ids = [row["agent_id"] for row in second["rows"]]
    assert second["cursor"] == first["next_cursor"]
    assert second_ids == expected_order[MAX_DIRECTORY_ROWS:]
    assert second["next_cursor"] is None
    assert len(first_ids + second_ids) == len(set(first_ids + second_ids))
    assert len(first_ids + second_ids) == first["registered_agent_count"]
    assert (
        second["row_count"] + second["omitted_row_count"]
        == second["registered_agent_count"]
    )


def test_registered_caller_beyond_the_first_page_keeps_its_scope() -> None:
    """Membership is the registry, not the page: the cap cannot deny a caller."""

    registered = [f"agent-{index:02d}" for index in range(MAX_DIRECTORY_ROWS + 1)]
    payload = _status_payload(registered)
    expected_order = sorted(set(registered) | {WORKING_AGENT, STALE_AGENT})

    beyond = build_peer_agent_directory(
        payload, caller_agent_id=expected_order[MAX_DIRECTORY_ROWS]
    )
    assert beyond["scope"]["gaps"] == []  # type: ignore[index]
    assert beyond["scope"]["caller_membership"] == "registered_agent"  # type: ignore[index]

    # A caller placed before the cursor is not on the page it reads, and still
    # must not be told it is unregistered.
    later = build_peer_agent_directory(
        payload,
        caller_agent_id="agent-00",
        cursor=expected_order[MAX_DIRECTORY_ROWS - 1],
    )
    assert later["scope"]["gaps"] == []  # type: ignore[index]
    assert "agent-00" not in [row["agent_id"] for row in later["rows"]]


def test_a_claim_that_outlived_its_registration_cannot_admit_its_claimant() -> None:
    """A Todo claim is a work relationship, not a registration a caller may use."""

    registered = [f"agent-{index:02d}" for index in range(MAX_DIRECTORY_ROWS + 6)]
    payload = _status_payload(registered)
    payload["todo_index"]["items"].append(
        {
            "role": "agent",
            "todo_id": "todo_directory_retained_claim",
            "goal_id": GOAL_ID,
            "status": "open",
            "priority": "P2",
            "task_class": "advancement_task",
            "action_kind": "implement",
            "claimed_by": "zz-unregistered",
            "text": "A claim whose Agent the Goal does not register.",
        }
    )

    # Paging must not change the answer: neither a fresh scan nor a later page
    # admits a caller whose only relationship is a claim.
    for cursor in (None, registered[MAX_DIRECTORY_ROWS - 1]):
        packet = build_peer_agent_directory(
            payload, caller_agent_id="zz-unregistered", cursor=cursor
        )
        assert packet["rows"] == []
        assert packet["row_count"] == 0
        assert packet["scope"]["caller_membership"] == "unregistered_agent"  # type: ignore[index]
        assert [gap["kind"] for gap in packet["scope"]["gaps"]] == [  # type: ignore[index]
            GAP_AUDIENCE_NOT_AUTHORIZED
        ]

        # The same page still serves a registered caller: the refusal is the
        # caller's membership, not the page a cursor selects.
        allowed = build_peer_agent_directory(
            payload, caller_agent_id="agent-00", cursor=cursor
        )
        assert allowed["scope"]["gaps"] == []  # type: ignore[index]
        assert allowed["rows"]


def test_a_retained_claim_row_is_not_marked_as_a_registered_member() -> None:
    """Diagnostic claim rows stay visible; registration stays the registry's."""

    payload = _payload_with_a_retained_claim([WORKING_AGENT, IDLE_AGENT, STALE_AGENT])

    packet = build_peer_agent_directory(payload, caller_agent_id=WORKING_AGENT)
    rows = _rows_by_agent(packet)

    assert rows["zz-unregistered"]["registered"] is False
    assert rows["zz-unregistered"]["work"]["todo_id"] == "todo_directory_retained_claim"  # type: ignore[index]
    assert rows[IDLE_AGENT]["registered"] is True


def _payload_with_a_retained_claim(registered: list[str]) -> dict[str, object]:
    """A Goal registry plus one Todo claim whose Agent it never registered."""

    payload = _status_payload(registered)
    payload["todo_index"]["items"].append(
        {
            "role": "agent",
            "todo_id": "todo_directory_retained_claim",
            "goal_id": GOAL_ID,
            "status": "open",
            "priority": "P2",
            "task_class": "advancement_task",
            "action_kind": "implement",
            "claimed_by": "zz-unregistered",
            "text": "A claim whose Agent the Goal does not register.",
        }
    )
    return payload


def test_a_retained_claim_never_grows_the_registered_total() -> None:
    """30 registered Agents plus one retained claim: the totals stay true."""

    registered = [f"agent-{index:02d}" for index in range(28)]
    registered.extend([WORKING_AGENT, STALE_AGENT])
    payload = _payload_with_a_retained_claim(registered)
    source_order = sorted({*registered, "zz-unregistered"})
    late_registered = registered[-1]

    first = build_peer_agent_directory(payload, caller_agent_id=late_registered)
    first_ids = [row["agent_id"] for row in first["rows"]]
    assert first_ids == source_order[:MAX_DIRECTORY_ROWS]
    # The claimant is carried, never counted: 30 registrations stay 30.
    assert first["registered_agent_count"] == len(registered)
    assert first["diagnostic_agent_count"] == 1
    assert first["row_count"] + first["omitted_row_count"] == (
        first["registered_agent_count"] + first["diagnostic_agent_count"]
    )
    assert first["next_cursor"] == source_order[MAX_DIRECTORY_ROWS - 1]

    last = build_peer_agent_directory(
        payload, caller_agent_id=late_registered, cursor=first["next_cursor"]
    )
    last_ids = [row["agent_id"] for row in last["rows"]]
    assert last_ids == source_order[MAX_DIRECTORY_ROWS:]
    assert last["next_cursor"] is None
    assert last["registered_agent_count"] == len(registered)
    assert last["diagnostic_agent_count"] == 1
    assert last["row_count"] + last["omitted_row_count"] == (
        last["registered_agent_count"] + last["diagnostic_agent_count"]
    )
    assert _rows_by_agent(last)["zz-unregistered"]["registered"] is False
    assert len(first_ids + last_ids) == len(set(first_ids + last_ids))
    # A registered caller sorting past the first page keeps its scope there.
    assert first["scope"]["gaps"] == []  # type: ignore[index]
    assert last["scope"]["gaps"] == []  # type: ignore[index]
    assert last["scope"]["caller_membership"] == "registered_agent"  # type: ignore[index]

    # A page past the end still declares the Goal instead of erasing it.
    empty = build_peer_agent_directory(
        payload, caller_agent_id=late_registered, cursor="zzz-after-the-last-id"
    )
    assert empty["rows"] == []
    assert empty["registered_agent_count"] == len(registered)
    assert empty["diagnostic_agent_count"] == 1
    assert empty["omitted_row_count"] == (
        empty["registered_agent_count"] + empty["diagnostic_agent_count"]
    )
    assert LIMITATION_ROWS_TRUNCATED in empty["limitations"]  # type: ignore[operator]

    # The retained claimant stays visible evidence and never a member: neither a
    # fresh scan nor a page admits it.
    for cursor in (None, first["next_cursor"]):
        refused = build_peer_agent_directory(
            payload, caller_agent_id="zz-unregistered", cursor=cursor
        )
        assert refused["rows"] == []
        assert [gap["kind"] for gap in refused["scope"]["gaps"]] == [  # type: ignore[index]
            GAP_AUDIENCE_NOT_AUTHORIZED
        ]


def test_rendered_directory_names_a_claimant_a_row_not_a_registered_agent() -> None:
    packet = build_peer_agent_directory(
        _payload_with_a_retained_claim([WORKING_AGENT, IDLE_AGENT, STALE_AGENT]),
        caller_agent_id=WORKING_AGENT,
    )

    rendered = render_agent_directory(packet)

    # Three registrations plus one diagnostic row: the header counts both kinds
    # apart, and the row says which it is instead of reading as a member.
    assert "4 of 4 directory rows, 3 registered Agents" in rendered
    assert "non-member rows: 1" in rendered
    assert "[not a registered member]" in rendered


def test_a_page_inside_the_published_evidence_keeps_its_lease_facts() -> None:
    payload = _payload_with_published_evidence([WORKING_AGENT, IDLE_AGENT, STALE_AGENT])

    packet = build_peer_agent_directory(
        payload, caller_agent_id=WORKING_AGENT, cursor="agent-idle"
    )

    assert LIMITATION_LEASE_STATE_NOT_PROJECTED not in packet["limitations"]  # type: ignore[operator]
    assert (
        _rows_by_agent(packet)[WORKING_AGENT]["work"]["lease_status"]  # type: ignore[index]
        == "active"
    )


def test_a_page_beyond_the_published_evidence_declares_lease_state_not_projected() -> None:
    """The payload's projection is capped too; a later page must say so."""

    registered = [
        *[f"agent-{index:02d}" for index in range(MAX_DIRECTORY_ROWS + 4)],
        WORKING_AGENT,
        STALE_AGENT,
    ]
    payload = _payload_with_published_evidence(registered)

    first = build_peer_agent_directory(payload, caller_agent_id=WORKING_AGENT)
    assert LIMITATION_LEASE_STATE_NOT_PROJECTED not in first["limitations"]  # type: ignore[operator]

    beyond = build_peer_agent_directory(
        payload, caller_agent_id=WORKING_AGENT, cursor=first["next_cursor"]
    )
    assert beyond["rows"]
    assert LIMITATION_LEASE_STATE_NOT_PROJECTED in beyond["limitations"]  # type: ignore[operator]


def test_cursor_is_a_position_and_an_empty_page_is_declared_not_erased() -> None:
    payload = _status_payload()

    positioned = build_peer_agent_directory(
        payload, caller_agent_id=WORKING_AGENT, cursor="agent-j"
    )
    assert [row["agent_id"] for row in positioned["rows"]] == [
        STALE_AGENT,
        WORKING_AGENT,
    ]
    assert positioned["cursor"] == "agent-j"
    assert positioned["next_cursor"] is None
    assert positioned["scope"]["gaps"] == []  # type: ignore[index]

    beyond = build_peer_agent_directory(
        payload, caller_agent_id=WORKING_AGENT, cursor="zzz-after-the-last-id"
    )
    assert beyond["rows"] == []
    assert beyond["row_count"] == 0
    assert beyond["cursor"] == "zzz-after-the-last-id"
    assert beyond["next_cursor"] is None
    assert beyond["scope"]["gaps"] == []  # type: ignore[index]
    assert beyond["registered_agent_count"] == 3
    assert LIMITATION_ROWS_TRUNCATED in beyond["limitations"]  # type: ignore[operator]


def test_a_cursor_that_cannot_be_published_is_rejected_not_echoed() -> None:
    with pytest.raises(ValueError):
        build_peer_agent_directory(
            _status_payload(),
            cursor="ghp_" + "1234567890abcdefghijklmnopqrstuvwxyz1234",
        )


def _directory_fixture(tmp_path, registered, state_text: str, provider: str = "sqlite"):
    from canonical_authority_fixture import initialize_canonical_source_fixture

    runtime, registry, state = tmp_path / "runtime", tmp_path / "registry.json", tmp_path / "STATE.md"
    state.write_text(state_text, encoding="utf-8")
    registry.write_text(json.dumps({
        "schema_version": "0.1",
        "common_runtime_root": str(runtime),
        "goals": [{
            "id": GOAL_ID, "coordination": {"registered_agents": registered},
            "repo": str(tmp_path), "state_file": str(state),
        }],
    }), encoding="utf-8")
    initialize_canonical_source_fixture(runtime, GOAL_ID, state_path=state, provider=provider)

    def run(*extra: str) -> dict[str, object]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exit_code = cli_main([
                "--registry", str(registry), "--format", "json", "agent-directory",
                "--goal-id", GOAL_ID, "--agent-id", registered[0], *extra,
            ])
        assert exit_code == 0, output.getvalue()
        return json.loads(output.getvalue())

    return runtime, run


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_directory_preserves_live_claim_evidence(tmp_path, provider) -> None:
    from loopx.chat.store import ChatSessionStore

    state = (
        "# Goal\n\n## Agent Todo\n\n- [ ] [P0] Check delivery.\n"
        "  <!-- loopx:todo todo_id=todo_old_claim status=open task_class=advancement_task "
        f"claimed_by={WORKING_AGENT} updated_at=2020-01-01T00%3A00%3A00Z -->\n"
    )
    runtime, run = _directory_fixture(tmp_path, [WORKING_AGENT], state, provider)
    store = ChatSessionStore(runtime)

    def check(*, stale: bool) -> None:
        packet = run()
        work = _rows_by_agent(packet)[WORKING_AGENT]["work"]
        assert work["claim_age_state"] == ("suspected_stale" if stale else "fresh")
        assert packet["rollup"]["stale_claims"] == ([WORKING_AGENT] if stale else [])

    check(stale=True)
    session = store.create_session(
        goal_id=GOAL_ID, agent_id="codex", managed_agent_id=WORKING_AGENT,
        managed_workspace_path=str(tmp_path), channel_id=f"agent.{WORKING_AGENT}",
        adapter_kind="codex_app_server", upstream_thread_id="worker-session",
    )
    check(stale=True)
    sid = session["session_id"]
    turn, created = store.create_turn(sid, client_turn_id="worker-turn", message="Check delivery.")
    assert created
    check(stale=False)
    store.update_turn(sid, turn["turn_id"], status="running")
    check(stale=False)
    store.update_turn(sid, turn["turn_id"], status="completed")
    check(stale=True)


def test_cli_agent_directory_continues_with_cursor(tmp_path) -> None:
    registered = [f"agent-{index:02d}" for index in range(MAX_DIRECTORY_ROWS + 4)]
    _, run = _directory_fixture(tmp_path, registered, "# Goal\n\n## Agent Todo\n\n")

    first = run()
    assert first["row_count"] == MAX_DIRECTORY_ROWS
    assert first["next_cursor"]

    second = run("--cursor", str(first["next_cursor"]))
    ids = [row["agent_id"] for row in first["rows"]] + [  # type: ignore[index]
        row["agent_id"] for row in second["rows"]  # type: ignore[index]
    ]
    assert sorted(ids) == registered
    assert len(ids) == len(set(ids))
    assert second["next_cursor"] is None


def test_rows_report_a_peer_route_without_selecting_one() -> None:
    payload = _status_payload()
    coordination = payload["run_history"]["goals"][0]["coordination"]
    coordination["thread_agent_bindings"] = [
        {
            "agent_id": WORKING_AGENT,
            "thread_id": "thread-app",
            "host_surface": "codex-app",
        },
        {
            "agent_id": WORKING_AGENT,
            "thread_id": "thread-cli",
            "host_surface": "codex-cli",
        },
    ]

    packet = build_peer_agent_directory(payload, caller_agent_id=WORKING_AGENT)
    rows = _rows_by_agent(packet)

    assert rows[WORKING_AGENT]["peer_route"]["outcome"] == "multiple_candidates"
    assert rows[WORKING_AGENT]["peer_route"]["candidate_count"] == 2
    assert rows[WORKING_AGENT]["peer_route"]["candidates"] == [
        {"thread_id": "thread-app", "host_surface": "codex-app"},
        {"thread_id": "thread-cli", "host_surface": "codex-cli"},
    ]
    assert rows[IDLE_AGENT]["peer_route"]["outcome"] == "no_candidate"
    assert rows[IDLE_AGENT]["peer_route"]["candidates"] == []
    # A route is a locator: it must not read as membership, presence or a lease.
    assert packet["scope"]["caller_membership"] == "registered_agent"
    assert LIMITATION_LEASE_STATE_NOT_PROJECTED in packet["limitations"]


def test_a_credential_shaped_candidate_is_withheld_not_erased() -> None:
    """Publication filters, it does not delete: the count keeps the truth."""

    payload = _status_payload()
    payload["run_history"]["goals"][0]["coordination"]["thread_agent_bindings"] = [
        {
            "agent_id": WORKING_AGENT,
            "thread_id": "ghp_" + "1234567890abcdefghijklmnopqrstuvwxyz1234",
            "host_surface": "codex-app",
        },
        {
            "agent_id": WORKING_AGENT,
            "thread_id": "thread-visible",
            "host_surface": "codex-app",
        },
    ]

    packet = build_peer_agent_directory(payload, caller_agent_id=WORKING_AGENT)
    route = _rows_by_agent(packet)[WORKING_AGENT]["peer_route"]

    assert route["candidate_count"] == 2
    assert route["candidates"] == [
        {"thread_id": "thread-visible", "host_surface": "codex-app"}
    ]
    assert route["withheld_candidate_count"] == 1
    assert LIMITATION_ROUTE_CANDIDATE_WITHHELD in packet["limitations"]
    validate_public_safe_value(packet, path="peer_agent_directory")


def test_the_published_candidate_list_respects_its_budget() -> None:
    payload = _status_payload()
    payload["run_history"]["goals"][0]["coordination"]["thread_agent_bindings"] = [
        {
            "agent_id": WORKING_AGENT,
            "thread_id": f"thread-{index}",
            "host_surface": "codex-app",
        }
        for index in range(5)
    ]

    packet = build_peer_agent_directory(payload, caller_agent_id=WORKING_AGENT)
    route = _rows_by_agent(packet)[WORKING_AGENT]["peer_route"]

    assert route["candidate_count"] == 5
    assert len(route["candidates"]) == MAX_ROUTE_CANDIDATES
    assert [item["thread_id"] for item in route["candidates"]] == [
        "thread-0",
        "thread-1",
        "thread-2",
    ]
    assert "withheld_candidate_count" not in route


@pytest.mark.parametrize("status", ["blocked", "deferred", "done"])
def test_canonical_identity_wins_over_stale_display_variants(status: str) -> None:
    payload = _status_payload([WORKING_AGENT])
    current = dict(payload["todo_index"]["items"][0], status=status, done=status in ("deferred", "done"))
    stale = dict(current, status="open", done=False, index=99,
        text="Old shorter display", selected_by="current_agent_claimed_todo")
    payload["attention_queue"] = {"items": [{"goal_id": GOAL_ID,
        "agent_todos": {"items": [current], "first_open_items": [stale]},
        "agent_lane_next_action": stale,
        "project_asset": {"agent_todos": {"items": [stale]}}}]}
    payload["todo_index"] = {"items": [dict(stale, source="attention_queue")]}

    management = build_agent_management_projection(payload)
    row = next(row for row in management["agents"] if row["agent_id"] == WORKING_AGENT)
    work = _rows_by_agent(build_peer_agent_directory(payload))[WORKING_AGENT]["work"]
    if status == "done":
        assert "current_todo" not in row
        assert work is None
        assert projected_agent_goals(payload)[GOAL_ID][WORKING_AGENT]["open_todo_ids"] == []
    else:
        assert row["current_todo"]["status"] == status
        assert work["todo_status"] == status


def test_stale_hint_cannot_restore_a_cleared_claim() -> None:
    payload = _status_payload([WORKING_AGENT])
    current = dict(payload["todo_index"]["items"][0])
    current.pop("claimed_by")
    stale = dict(current, claimed_by=WORKING_AGENT, agent_id=WORKING_AGENT)
    payload["attention_queue"] = {"items": [{"goal_id": GOAL_ID,
        "agent_todos": {"items": [current]}, "agent_lane_next_action": stale}]}
    payload["todo_index"] = {"items": []}
    assert _rows_by_agent(build_peer_agent_directory(payload))[WORKING_AGENT]["work"] is None
    assert projected_agent_goals(payload)[GOAL_ID][WORKING_AGENT]["open_todo_ids"] == []


def test_unavailable_source_does_not_resurrect_project_asset_or_hint() -> None:
    payload = _status_payload([WORKING_AGENT])
    stale = payload["todo_index"]["items"][0]
    payload["attention_queue"] = {"items": [{"goal_id": GOAL_ID,
        "todo_source": "unavailable", "agent_lane_next_action": stale,
        "project_asset": {"agent_todos": {"items": [stale]}}}]}
    payload["todo_index"]["items"] = []
    packet = build_peer_agent_directory(payload)
    assert _rows_by_agent(packet)[WORKING_AGENT]["work"] is None
    assert projected_agent_goals(payload)[GOAL_ID][WORKING_AGENT]["open_todo_ids"] == []


def test_collect_agent_execution_facts_reads_live_core_managed_session_and_ignores_stale_busy(tmp_path) -> None:
    from datetime import UTC, datetime, timedelta
    import json
    from loopx.control_plane.agents.execution_facts import collect_agent_execution_facts
    from loopx.control_plane.agents.management_projection import build_agent_management_projection

    payload = _status_payload([WORKING_AGENT])
    for item in payload["todo_index"]["items"]:
        item["status"] = "open"
        item["task_class"] = "advancement_task"
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    live_dir = tmp_path / "chat" / "sessions" / "sess_live_001"
    (live_dir / "turns").mkdir(parents=True)
    (live_dir / "turns" / "turn_active_1.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    (live_dir / "session.json").write_text(
        json.dumps({
            "session_id": "sess_live_001",
            "goal_id": GOAL_ID,
            "managed_agent_id": WORKING_AGENT,
            "status": "busy",
            "active_turn_id": "turn_active_1",
            "last_activity_at": now_iso,
        }),
        encoding="utf-8",
    )
    facts = collect_agent_execution_facts(runtime_root=tmp_path, status_payload=payload)
    assert facts is not None
    assert facts[WORKING_AGENT]["managed_session_active_goal_ids"] == [GOAL_ID]
    assert facts[WORKING_AGENT]["managed_session_id"] == "sess_live_001"
    assert facts[WORKING_AGENT]["managed_session_activity_at"] == now_iso

    projection = build_agent_management_projection(payload, execution_facts=facts)
    row = next(item for item in projection["agents"] if item["agent_id"] == WORKING_AGENT)
    assert row["state"] == "executing"
    assert row["last_activity_at"] == now_iso
    assert "stale_claim_hint" not in row

    # A days-old crashed busy session must NOT falsely report executing.
    stale_iso = (datetime.now(UTC) - timedelta(hours=10)).isoformat().replace("+00:00", "Z")
    (live_dir / "session.json").write_text(
        json.dumps({
            "session_id": "sess_live_001",
            "goal_id": GOAL_ID,
            "managed_agent_id": WORKING_AGENT,
            "status": "busy",
            "active_turn_id": "turn_active_1",
            "last_activity_at": stale_iso,
        }),
        encoding="utf-8",
    )
    stale_facts = collect_agent_execution_facts(runtime_root=tmp_path, status_payload=payload)
    assert stale_facts is not None
    assert not stale_facts[WORKING_AGENT].get("managed_session_active_goal_ids")


def test_idle_managed_session_preserves_stale_claim_hint_and_status_reads_sessions_once_across_goals(
    tmp_path, monkeypatch
) -> None:
    from datetime import UTC, datetime, timedelta
    import json
    from loopx.control_plane.agents import execution_facts as ef_mod
    from loopx.control_plane.agents.management_projection import build_agent_management_projection

    old_iso = (datetime.now(UTC) - timedelta(hours=72)).isoformat().replace("+00:00", "Z")
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    def _multi_goal_payload(goal_count: int) -> dict:
        goals = []
        todos = []
        for idx in range(goal_count):
            gid = GOAL_ID if idx == 0 else f"other-goal-{idx}"
            aid = WORKING_AGENT if idx == 0 else f"worker-{idx}"
            goals.append({"id": gid, "coordination": {"registered_agents": [aid]}})
            todos.append({
                "todo_id": f"todo_old_{idx}",
                "goal_id": gid,
                "role": "agent",
                "status": "open",
                "priority": "P0",
                "text": "Untouched claim",
                "task_class": "advancement_task",
                "claimed_by": aid,
                "updated_at": old_iso,
            })
        return {"run_history": {"goals": goals}, "todo_index": {"items": todos}}

    # Populate 260 closed unrelated sessions + 1 freshly created idle session (no turns).
    sessions_root = tmp_path / "chat" / "sessions"
    for idx in range(260):
        sdir = sessions_root / f"closed_{idx:03d}"
        sdir.mkdir(parents=True)
        (sdir / "session.json").write_text(
            json.dumps({
                "session_id": f"closed_{idx:03d}",
                "goal_id": "archived-goal",
                "managed_agent_id": "archived-agent",
                "status": "closed",
                "last_activity_at": now_iso,
            }),
            encoding="utf-8",
        )
    idle_dir = sessions_root / "sess_idle_empty"
    idle_dir.mkdir(parents=True)
    (idle_dir / "session.json").write_text(
        json.dumps({
            "session_id": "sess_idle_empty",
            "goal_id": GOAL_ID,
            "managed_agent_id": WORKING_AGENT,
            "status": "ready",
            "active_turn_id": None,
            "last_activity_at": now_iso,
        }),
        encoding="utf-8",
    )

    # Empty idle session preserves card activity timestamp but MUST NOT clear suspected_stale.
    one_goal_payload = _multi_goal_payload(1)
    orig_read = ef_mod._read_managed_session_json
    read_counts: list[int] = []

    def _counting_read(path):
        if path.name == "session.json":
            read_counts[-1] += 1
        return orig_read(path)

    monkeypatch.setattr(ef_mod, "_read_managed_session_json", _counting_read)

    read_counts.append(0)
    facts_1 = ef_mod.collect_agent_execution_facts(runtime_root=tmp_path, status_payload=one_goal_payload)
    assert facts_1 is not None
    assert not facts_1[WORKING_AGENT].get("managed_session_active_goal_ids")
    proj_idle = build_agent_management_projection(one_goal_payload, execution_facts=facts_1)
    row_idle = next(item for item in proj_idle["agents"] if item["agent_id"] == WORKING_AGENT)
    assert row_idle["last_activity_at"] == now_iso
    assert (row_idle.get("stale_claim_hint") or {}).get("state") == "suspected_stale"

    # Adding 7 more Goals must NOT re-read session.json files (261 reads, not 261 * 8).
    read_counts.append(0)
    facts_8 = ef_mod.collect_agent_execution_facts(runtime_root=tmp_path, status_payload=_multi_goal_payload(8))
    assert facts_8 is not None
    assert read_counts[0] == 261
    assert read_counts[1] == 261


def test_collect_agent_execution_facts_filters_by_goal_before_capping_unrelated_sessions(tmp_path) -> None:
    from datetime import UTC, datetime
    import json
    from loopx.control_plane.agents.execution_facts import collect_agent_execution_facts
    from loopx.control_plane.agents.management_projection import build_agent_management_projection

    payload = _status_payload([WORKING_AGENT])
    for item in payload["todo_index"]["items"]:
        item["status"] = "open"
        item["task_class"] = "advancement_task"
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    sessions_root = tmp_path / "chat" / "sessions"
    for idx in range(260):
        other_dir = sessions_root / f"0000-other-{idx:04d}"
        other_dir.mkdir(parents=True)
        (other_dir / "session.json").write_text(
            json.dumps({
                "session_id": f"0000-other-{idx:04d}",
                "goal_id": "unrelated-goal",
                "managed_agent_id": "other-agent",
                "status": "closed",
                "last_activity_at": now_iso,
            }),
            encoding="utf-8",
        )
    live_dir = sessions_root / "zzzz-live-session"
    (live_dir / "turns").mkdir(parents=True)
    (live_dir / "turns" / "turn_live_1.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    (live_dir / "session.json").write_text(
        json.dumps({
            "session_id": "zzzz-live-session",
            "goal_id": GOAL_ID,
            "managed_agent_id": WORKING_AGENT,
            "status": "busy",
            "active_turn_id": "turn_live_1",
            "last_activity_at": now_iso,
        }),
        encoding="utf-8",
    )
    facts = collect_agent_execution_facts(runtime_root=tmp_path, status_payload=payload)
    assert facts is not None
    assert facts[WORKING_AGENT]["managed_session_active_goal_ids"] == [GOAL_ID]
    assert facts[WORKING_AGENT]["managed_session_id"] == "zzzz-live-session"
    projection = build_agent_management_projection(payload, execution_facts=facts)
    row = next(item for item in projection["agents"] if item["agent_id"] == WORKING_AGENT)
    assert row["state"] == "executing"
    assert "stale_claim_hint" not in row

    # A running Turn belonging to a different session or ID cannot prove activity here.
    for mismatch in ({"session_id": "other-session"}, {"turn_id": "other-turn"}):
        (live_dir / "turns" / "turn_live_1.json").write_text(
            json.dumps({"status": "running", **mismatch}), encoding="utf-8",
        )
        mismatched = collect_agent_execution_facts(runtime_root=tmp_path, status_payload=payload)
        assert mismatched is not None
        assert not mismatched[WORKING_AGENT].get("managed_session_active_goal_ids")

    # Finished Turn record must NOT report executing.
    (live_dir / "turns" / "turn_live_1.json").write_text(json.dumps({"status": "completed"}), encoding="utf-8")
    finished_facts = collect_agent_execution_facts(runtime_root=tmp_path, status_payload=payload)
    assert finished_facts is not None
    assert not finished_facts[WORKING_AGENT].get("managed_session_active_goal_ids")
    finished_row = next(
        item for item in build_agent_management_projection(payload, execution_facts=finished_facts)["agents"]
        if item["agent_id"] == WORKING_AGENT
    )
    assert finished_row["state"] != "executing"

    # Missing active Turn record must fail closed (never infer executing from busy session alone).
    (live_dir / "turns" / "turn_live_1.json").unlink()
    missing_facts = collect_agent_execution_facts(runtime_root=tmp_path, status_payload=payload)
    assert missing_facts is not None
    assert not missing_facts[WORKING_AGENT].get("managed_session_active_goal_ids")
    missing_row = next(
        item for item in build_agent_management_projection(payload, execution_facts=missing_facts)["agents"]
        if item["agent_id"] == WORKING_AGENT
    )
    assert missing_row["state"] != "executing"


@pytest.mark.parametrize("status", ["queued", "running"])
def test_only_work_in_the_claim_goal_clears_a_stale_hint(tmp_path, status) -> None:
    from loopx.chat.store import ChatSessionStore
    from loopx.control_plane.agents.execution_facts import collect_agent_execution_facts

    store = ChatSessionStore(tmp_path)
    goals = ["busy-goal", "claim-goal"]
    payload = {
        "run_history": {"goals": [
            {"id": goal, "coordination": {"registered_agents": [WORKING_AGENT]}}
            for goal in goals
        ]},
        "todo_index": {"items": [{
            "todo_id": "todo_old_claim", "goal_id": "claim-goal", "status": "open", "role": "agent",
            "task_class": "advancement_task", "claimed_by": WORKING_AGENT, "updated_at": SUSPECTED_STALE_AT,
            "text": "Confirm delivery",
        }]},
    }

    def observe():
        facts = collect_agent_execution_facts(runtime_root=tmp_path, status_payload=payload)
        projection = build_agent_management_projection(payload, execution_facts=facts)
        row = next(row for row in projection["agents"] if row["agent_id"] == WORKING_AGENT)
        packet = build_peer_agent_directory(
            {**payload, "agent_management_projection": projection}, goal_id="claim-goal", caller_agent_id=WORKING_AGENT,
        )
        assert (WORKING_AGENT in packet["rollup"]["stale_claims"]) == ("stale_claim_hint" in row)
        return row

    for goal in goals:
        session = store.create_session(
            goal_id=goal, agent_id="codex", managed_agent_id=WORKING_AGENT,
            managed_workspace_path=str(tmp_path), channel_id=f"agent.{WORKING_AGENT}",
            adapter_kind="codex_app_server", upstream_thread_id=f"thread-{goal}",
        )
        assert observe()["stale_claim_hint"]["state"] == "suspected_stale"
        session_id = session["session_id"]
        turn, created = store.create_turn(session_id, client_turn_id=f"check-{goal}", message="Check progress")
        assert created
        if status == "running":
            store.update_turn(session_id, turn["turn_id"], status=status)
        row = observe()
        assert row["state"] == "executing"
        assert row["current_todo"]["goal_id"] == "claim-goal"
        if goal == "busy-goal":
            assert row["stale_claim_hint"]["state"] == "suspected_stale"
        else:
            assert "stale_claim_hint" not in row

    store.update_turn(session_id, turn["turn_id"], status="completed")
    row = observe()
    assert row["state"] == "executing"
    assert row["stale_claim_hint"]["state"] == "suspected_stale"


def test_directory_separates_current_records_from_other_work_and_released_leases() -> None:
    payload = _status_payload()
    items = payload["todo_index"]["items"]
    current = items[0]
    current.update(resume_when="pr_merged:demo/project#42", priority="P0")
    items.append(dict(current, todo_id="todo_separate_job", priority="P2", note="other work",
                      resume_when="pr_merged:demo/other#77"))
    facts = {WORKING_AGENT: {"lease": {"status": "released"}}}

    def read():
        return build_peer_agent_directory(payload, caller_agent_id=IDLE_AGENT, execution_facts=facts)

    packet = read()
    row = _rows_by_agent(packet)[WORKING_AGENT]
    assert row["observation_refs"] == ["todo:todo_separate_job:note"]
    assert "record_refs" not in row["work"]
    assert row["work"]["resume_dependency"] == {"kind": "pr_merged", "target": "demo/project#42"}
    assert row["work"]["claimed_by"] == WORKING_AGENT
    assert row["work"]["lease_scope"] == "agent"
    assert "request_peer" in packet["collaboration"]["request"]
    assert "handoff inspect" in packet["collaboration"]["transfer"]
    assert "waits_for=pr_merged:demo/project#42" in render_agent_directory(packet)
    validate_public_safe_value(packet, path="peer_agent_directory")

    current.update(status="open", resume_when=None, evidence="prior wait demo/project#42")
    resumed = read()
    work = _rows_by_agent(resumed)[WORKING_AGENT]["work"]
    assert work["record_refs"] == ["todo:todo_directory_blocked:evidence"]
    assert "resume_dependency" not in work
    assert "revision" not in resumed["collaboration"]
    assert "prior wait" not in json.dumps(resumed)

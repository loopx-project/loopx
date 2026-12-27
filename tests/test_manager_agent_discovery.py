"""Discovery searches the allowed inventory; a delivery list is not that scope."""

import json
import subprocess
import sys

import pytest

from loopx.capabilities.manager_context.inspection import ManagerInspection, TOOL_NAME
from loopx.control_plane.runtime.public_safety import validate_public_safe_value


def setup(tmp_path, *, owner=True, scope=None, valid=lambda: True):
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [
        {"id": "research", "coordination": {
            "registered_agents": [f"worker-{i:02}" for i in range(35)],
            "agent_profiles": {"worker-34": {"profile_role": "reviewer", "scope_summary": "Independent PR review"}},
        }},
        {"id": "history", "activation": {"state": "stopped"}, "registered_agents": ["old-worker"]},
        {"id": "private", "registered_agents": ["hidden-worker"]},
    ]}))
    records = []
    inspector = ManagerInspection(
        context={"scope": "owner_global" if owner else "external_goal_scope", "goals": []},
        registry_path=registry, runtime_root=tmp_path, owner_scope=owner,
        scope_valid=valid, record=records.append,
        discovery_scope=scope or (lambda: None if owner else ["research"]),
        delegation_authority=lambda: {"mode": "context_only", "targets": [{"goal_id": "research", "agent_id": "worker-00"}]},
    )
    return registry, inspector, records


def test_full_inventory_search_is_independent_of_initial_portfolio_and_delivery(tmp_path):
    _, reader, records = setup(tmp_path)
    result = reader.read(TOOL_NAME, {"view": "agents", "query": "PR REVIEW"})
    assert result["ok"] and result["matched"] == 1
    row = result["rows"][0]
    assert row["agent_id"] == "worker-34"  # beyond both historical 8/24 row caps
    assert row["context_delivery"] == "not_granted"
    assert row["execution_readiness"] == "not_checked"
    assert len(records) == 1
    offset, found, revisions = 0, [], set()
    while offset is not None:
        page = reader.read(TOOL_NAME, {"view": "agents", "goal_id": "research", "offset": offset})
        found.extend(r["agent_id"] for r in page["rows"])
        revisions.add(page["source"]["source_revision"])
        offset = page["next_offset"]
    assert found == [f"worker-{i:02}" for i in range(35)]
    assert len(revisions) == 1


def test_audience_scope_is_distinct_from_sender_delivery_and_cannot_leak(tmp_path):
    _, reader, _ = setup(tmp_path, owner=False)
    all_rows = reader.read(TOOL_NAME, {"view": "agents"})
    assert all_rows["matched"] == 35
    assert all_rows["rows"][0]["context_delivery"] == "allowed"
    assert reader.read(TOOL_NAME, {"view": "agents", "query": "hidden"})["matched"] == 0
    assert reader.read(TOOL_NAME, {"view": "agents", "goal_id": "private"})["error"] == "goal_outside_available_scope"


def test_repeated_roles_expose_scoped_binding_context_without_host_access(tmp_path, monkeypatch):
    registry, reader, records = setup(tmp_path, owner=False, scope=lambda: ["research", "new-work"])
    data = json.loads(registry.read_text())
    data["goals"][0]["coordination"] = {
        "registered_agents": ["operations"],
        "agent_profiles": {"operations": {"scope_summary": "Existing project operations"}},
        "thread_agent_bindings": [{"agent_id": "operations", "host_surface": "codex-app",
                                   "thread_id": "private-host-address"}],
    }
    data["goals"].append({"id": "new-work", "registered_agents": ["operations"]})
    registry.write_text(json.dumps(data))

    def no_host_access(*args, **kwargs):
        raise AssertionError("directory must not read host stores")

    monkeypatch.setattr("loopx.control_plane.collaboration.peer_host_route.codex_thread_observers", no_host_access)
    result = reader.read(TOOL_NAME, {"view": "agents", "query": "operations"})
    assert result["matched"] == 2
    rows = {row["goal_id"]: row for row in result["rows"]}
    assert rows["research"]["host_surfaces"] == ["codex-app"]
    assert rows["research"]["registered_host_binding"] == {
        "outcome": "single_candidate", "candidate_count": 1,
        "address_shared": False, "scope": "goals_supplied",
    }
    assert rows["new-work"]["host_surfaces"] == []
    assert rows["new-work"]["registered_host_binding"]["outcome"] == "no_candidate"
    assert rows["new-work"]["registered_host_binding"]["candidate_count"] == 0
    assert reader.read(TOOL_NAME, {"view": "agents", "query": "codex-app"})["matched"] == 1
    assert all(row["execution_readiness"] == "not_checked" for row in rows.values())
    assert all(row["context_delivery"] == "not_granted" for row in rows.values())
    assert "private-host-address" not in json.dumps(result)
    assert "hidden-worker" not in json.dumps(result)
    assert records[0] == result
    assert not (tmp_path / "manager-context").exists()


def test_directory_binding_summary_keeps_multiple_and_shared_addresses(tmp_path):
    registry, reader, _ = setup(tmp_path)
    data = json.loads(registry.read_text())
    data["goals"][0]["coordination"]["thread_agent_bindings"] = [
        {"agent_id": agent, "host_surface": "codex-app", "thread_id": thread}
        for agent, thread in [("worker-00", "shared"), ("worker-34", "shared"),
                              ("worker-34", "alternative")]
    ]
    registry.write_text(json.dumps(data))
    page = reader.read(TOOL_NAME, {"view": "agents", "query": "worker-34"})
    assert page["rows"][0]["registered_host_binding"] == {
        "outcome": "multiple_candidates", "candidate_count": 2,
        "address_shared": True, "scope": "goals_supplied",
    }
    assert page["rows"][0]["execution_readiness"] == "not_checked"


@pytest.mark.parametrize(
    "unsafe_surface",
    [
        "/Users/alice/private-host",
        "~/private-host",
        "file:///tmp/private-host",
        "./local-host",
        "ghp_" + "1234567890abcdefghijklmnopqrstuvwxyz1234",
        "token:secret-value",
    ],
)
def test_private_host_surface_is_withheld_from_discovery_and_cli_export(tmp_path, unsafe_surface):
    registry, reader, _ = setup(tmp_path, owner=False)
    data = json.loads(registry.read_text())
    data["goals"][0]["coordination"]["thread_agent_bindings"] = [
        {"agent_id": "worker-00", "host_surface": unsafe_surface, "thread_id": "bound-only-unsafe"},
        {"agent_id": "worker-34", "host_surface": unsafe_surface, "thread_id": "bound-unsafe"},
        {"agent_id": "worker-34", "host_surface": "codex-app", "thread_id": "bound-safe"},
    ]
    registry.write_text(json.dumps(data))

    restricted = reader.read(TOOL_NAME, {"view": "agents", "goal_id": "research", "limit": 12})
    validate_public_safe_value(restricted, path="manager_inspection.agents")
    assert unsafe_surface not in json.dumps(restricted)
    rows = {row["agent_id"]: row for row in restricted["rows"]}
    assert rows["worker-00"]["host_surfaces"] == []
    assert rows["worker-00"]["registered_host_binding"] == {
        "outcome": "single_candidate",
        "candidate_count": 1,
        "address_shared": False,
        "scope": "goals_supplied",
    }
    assert reader.read(TOOL_NAME, {"view": "agents", "query": unsafe_surface})["matched"] == 0

    exported = subprocess.run(
        [
            sys.executable, "-m", "loopx.cli", "--registry", str(registry),
            "--runtime-root", str(tmp_path / "runtime"), "--format", "json",
            "goal-portfolio", "--manager-view", "agents", "--query", "worker-34",
            "--goal-id", "research",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert unsafe_surface not in exported.stdout
    page = json.loads(exported.stdout)
    validate_public_safe_value(page, path="goal_portfolio.agents")
    assert page["rows"][0]["host_surfaces"] == ["codex-app"]
    assert page["rows"][0]["registered_host_binding"] == {
        "outcome": "multiple_candidates",
        "candidate_count": 2,
        "address_shared": False,
        "scope": "goals_supplied",
    }


def test_stopped_is_historical_not_a_delivery_target(tmp_path):
    _, reader, _ = setup(tmp_path)
    assert reader.read(TOOL_NAME, {"view": "agents", "query": "old-worker"})["matched"] == 0
    result = reader.read(TOOL_NAME, {"view": "agents", "query": "old-worker", "include_stopped": True})
    assert result["rows"][0]["context_delivery"] == "goal_stopped"


def test_no_match_does_not_hide_unreadable_inventory(tmp_path):
    registry, reader, _ = setup(tmp_path)
    registry.write_text("{")
    result = reader.read(TOOL_NAME, {"view": "agents"})
    assert not result["ok"] and result["unknown"] and result["matched"] is None
    assert result["error"] == "agent_inventory_unavailable"


def test_revocation_during_discovery_discards_evidence(tmp_path):
    checks = iter([True, False])
    _, reader, records = setup(tmp_path, valid=lambda: next(checks))
    assert reader.read(TOOL_NAME, {"view": "agents"}) == {"ok": False, "error": "authorization_changed"}
    assert not records


def test_null_external_scope_never_becomes_owner_scope(tmp_path):
    _, reader, records = setup(tmp_path, owner=False, scope=lambda: None)
    assert reader.read(TOOL_NAME, {"view": "agents"})["error"] == "authorization_changed"
    assert not records


def test_goal_chat_cannot_inherit_owner_global_discovery(tmp_path):
    _, reader, _ = setup(tmp_path, scope=lambda: ["research"])
    reader.context["scope"] = "owner_goal"
    assert reader.read(TOOL_NAME, {"view": "agents", "query": "hidden"})["matched"] == 0


@pytest.mark.parametrize("arguments", [
    {"view": "portfolio", "query": "review"},
    {"view": "agents", "query": False},
    {"view": "agents", "query": "x" * 201},
])
def test_invalid_search_never_reads_source(tmp_path, arguments):
    _, reader, records = setup(tmp_path)
    assert reader.read(TOOL_NAME, arguments)["error"] == "invalid_arguments"
    assert not records


def test_real_cli_export_reaches_owner_beyond_old_caps_without_a_live_provider(tmp_path):
    registry, _, _ = setup(tmp_path)
    result = subprocess.run([
        sys.executable, "-m", "loopx.cli", "--registry", str(registry),
        "--runtime-root", str(tmp_path / "runtime"), "--format", "json",
        "goal-portfolio", "--manager-view", "agents", "--query", "PR review",
        "--goal-id", "research",
    ], capture_output=True, text=True, check=True)
    page = json.loads(result.stdout)
    assert page["schema_version"] == "manager_evidence_page_v1"
    assert [r["agent_id"] for r in page["rows"]] == ["worker-34"]
    assert page["rows"][0]["context_delivery"] == "not_checked"
    assert not (tmp_path / "runtime" / "chat").exists()


@pytest.mark.parametrize("tool", [TOOL_NAME, "loopx_context_read"])
@pytest.mark.parametrize("source_failure", ["missing", "malformed", "invalid_inventory"])
def test_conversation_resolves_existing_peer_from_real_read_only_host_store(tmp_path, monkeypatch, tool, source_failure):
    import sqlite3

    registry, reader, records = setup(tmp_path, owner=False)
    content = json.loads(registry.read_text())
    content["goals"][0]["coordination"]["thread_agent_bindings"] = [
        {"agent_id": "worker-34", "host_surface": "codex-app", "thread_id": name}
        for name in ("old", "current")
    ]
    registry.write_text(json.dumps(content))
    home = tmp_path / "host"
    home.mkdir()
    rollout = home / "current.jsonl"
    rollout.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": "current", "model_provider": "openai"}}) + "\n"
        + json.dumps({"timestamp": "2026-01-01T00:00:00Z", "type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-1"}}) + "\n"
        + json.dumps({"timestamp": "2026-01-01T00:00:00Z", "type": "turn_context", "payload": {"turn_id": "turn-1", "model": "gpt-6.1-sol", "effort": "max"}}) + "\n"
        + json.dumps({"timestamp": "2026-01-01T00:00:00Z", "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-1"}}) + "\n"
    )
    db = home / "state_5.sqlite"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE threads(id TEXT, rollout_path TEXT, archived INTEGER)")
        connection.executemany("INSERT INTO threads VALUES(?,?,?)", [("old", "", 1), ("current", str(rollout), 0)])
    monkeypatch.setenv("LOOPX_CODEX_HOMES", str(home))
    before = [p.read_bytes() for p in (registry, db, rollout)]
    result = reader.read(tool, {"view": "agent_route", "goal_id": "research", "agent_id": "worker-34"})
    assert result["status"] == "resolved"
    assert result["selected_route"] == {"host_surface": "codex-app", "thread_id": "current"}
    assert result["host_observation"]["state"] == "idle"
    assert result["execution_identity"]["status"] == "runtime_reported"
    assert result["execution_identity"]["model"] == "gpt-6.1-sol"
    assert result["execution_identity"]["provider"] == "OpenAI"
    assert result["execution_identity"]["reasoning_effort"] == "max"
    assert result["execution_identity"]["active_turn_verified"] is False
    assert result["host_delivery"] == "not_attempted" and result["authority"] == "locator_only"
    assert records == [result]
    assert before == [p.read_bytes() for p in (registry, db, rollout)]
    assert not (tmp_path / "manager-context").exists()
    if source_failure == "missing":
        registry.unlink()
    else:
        registry.write_text("{" if source_failure == "malformed" else '{"goals": null}')
    unavailable = reader.read(tool, {"view": "agent_route", "goal_id": "research", "agent_id": "worker-34"})
    assert unavailable["ok"] is False and unavailable["unknown"] is True
    assert unavailable["status"] == "unavailable"
    assert unavailable["reason"] == "agent_inventory_unavailable"
    assert unavailable["candidate_count"] is None and unavailable["selected_route"] is None
    assert unavailable["host_delivery"] == "not_attempted" and unavailable["authority"] == "locator_only"
    assert reader.read(tool, {"view": "agents"})["unknown"] is True
    registry.write_bytes(before[0])
    recovered = reader.read(tool, {"view": "agent_route", "goal_id": "research", "agent_id": "worker-34"})
    assert recovered["status"] == "resolved" and recovered["selected_route"] == result["selected_route"]
    assert before == [p.read_bytes() for p in (registry, db, rollout)]
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE threads SET archived=0 WHERE id='old'")
    ambiguous = reader.read(tool, {"view": "agent_route", "goal_id": "research", "agent_id": "worker-34"})
    # Missing rollout evidence is unknown, not permission to discard the old binding.
    assert ambiguous["status"] == "ambiguous" and ambiguous["selected_route"] is None
    exact = reader.read(tool, {"view": "agent_route", "goal_id": "research", "agent_id": "worker-34",
                               "thread_link": "codex://threads/current"})
    assert exact["status"] == "resolved" and exact["selected_route"]["thread_id"] == "current"
    assert exact["host_delivery"] == "not_attempted"


def test_route_read_obeys_live_audience_scope_before_observing_host(tmp_path, monkeypatch):
    _, reader, records = setup(tmp_path, owner=False)
    def forbidden(*args, **kwargs):
        pytest.fail("out-of-scope host must not be observed")
    monkeypatch.setattr("loopx.control_plane.collaboration.peer_host_route.resolve_peer_host_route", forbidden)
    result = reader.read(TOOL_NAME, {"view": "agent_route", "goal_id": "private", "agent_id": "hidden-worker"})
    assert result["error"] == "goal_outside_available_scope"
    assert not records


def test_route_read_discards_evidence_after_scope_revocation(tmp_path):
    checks = iter([True, False])
    _, reader, records = setup(tmp_path, owner=False, valid=lambda: next(checks))
    assert reader.read(TOOL_NAME, {"view": "agent_route", "goal_id": "research", "agent_id": "worker-34"}) == {
        "ok": False, "error": "authorization_changed"}
    assert not records


@pytest.mark.parametrize("arguments", [
    {"view": "agent_route", "agent_id": "worker-34"},
    {"view": "agent_route", "goal_id": "research"},
    {"view": "agents", "agent_id": "worker-34"},
    {"view": "agents", "thread_link": "codex://threads/current"},
])
def test_invalid_route_read_is_repairable_and_effect_free(tmp_path, arguments):
    _, reader, records = setup(tmp_path)
    result = reader.read(TOOL_NAME, arguments)
    assert result["error"] == "invalid_arguments" and result["rejected_arguments"]
    assert not records


def test_unconfigured_remote_route_cannot_fall_back_to_local_host(tmp_path):
    _, reader, records = setup(tmp_path)
    result = reader.read(TOOL_NAME, {"view": "agent_route", "source_id": "ssh:remote",
        "goal_id": "research", "agent_id": "worker-34"})
    assert result["error"] == "source_outside_available_scope"
    assert records == [result]


def test_manager_views_discover_and_resolve_in_process_managed_runtime_peer(tmp_path, monkeypatch):
    from loopx.chat.store import ChatSessionStore

    chat_root = tmp_path / "live-chat-runtime"
    monkeypatch.setenv("LOOPX_CHAT_RUNTIME_ROOTS", "")
    registry, reader, records = setup(tmp_path, owner=False)
    store = ChatSessionStore(chat_root)
    reader.source_store = store
    active = store.create_session(
        goal_id="research",
        agent_id="agy-cli",
        adapter_kind="oar_runtime",
        upstream_thread_id="upstream-worker-34",
        managed_agent_id="worker-34",
        managed_workspace_path=str(tmp_path),
        channel_id="agent.worker-34",
    )
    store.update_session(
        active["session_id"],
        status="busy",
        continue_goal=True,
        agent_model_id="gemini-4-carbon",
        agent_reasoning_effort="high",
    )
    before_registry = registry.read_bytes()

    with monkeypatch.context() as guard:
        guard.setattr(
            "loopx.control_plane.collaboration.managed_peer_sessions._scan_session_metadata",
            lambda *_: pytest.fail("ordinary inventory must not scan Chat sessions"),
        )
        agents = reader.read(TOOL_NAME, {"view": "agents", "query": "PR REVIEW"})
        denied = reader.read(
            TOOL_NAME, {"view": "agent_route", "goal_id": "private", "agent_id": "hidden-worker"},
        )
    assert denied["error"] == "goal_outside_available_scope"
    assert agents["ok"] is True and agents["matched"] == 1
    assert agents["rows"][0]["host_surfaces"] == []
    assert agents["rows"][0]["registered_host_binding"]["candidate_count"] == 0

    route = reader.read(
        TOOL_NAME,
        {"view": "agent_route", "goal_id": "research", "agent_id": "worker-34"},
    )
    assert route["status"] == "resolved"
    assert route["selected_route"] == {
        "host_surface": "managed_runtime",
        "thread_id": active["session_id"],
    }
    assert route["host_observation"]["state"] == "turn_open"
    assert route["managed_runtime"]["continue_goal"] is True
    assert route["managed_runtime"]["active_turn_open"] is True
    assert registry.read_bytes() == before_registry
    validate_public_safe_value(route, path="agent_route")

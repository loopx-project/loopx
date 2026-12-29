from __future__ import annotations

import http.client
import json
from pathlib import Path
import threading
from unittest.mock import patch

import pytest

import loopx.chat.server as chat_server
from loopx.chat.store import ChatSessionStore
from loopx.global_registry import sync_project_registry_to_global
from loopx.history import load_registry
from loopx.registry import registry_goals


def _write_project_registry(repo: Path, goal_id: str, registered_agents: list[str] | None = None) -> Path:
    reg_dir = repo / ".loopx"
    state_dir = reg_dir / "goals" / goal_id
    state_dir.mkdir(parents=True, exist_ok=True)
    state_file = state_dir / "ACTIVE_GOAL_STATE.md"
    state_file.write_text("# Active Goal State\n", encoding="utf-8")
    goal: dict[str, object] = {
        "id": goal_id,
        "title": "Demo Goal",
        "repo": str(repo),
        "state_file": str(state_file),
    }
    if registered_agents is not None:
        goal["coordination"] = {
            "agent_model": "peer_v1",
            "registered_agents": list(registered_agents),
        }
    reg_path = reg_dir / "registry.json"
    reg_path.write_text(json.dumps({"schema_version": "loopx_registry_v1", "goals": [goal]}, indent=2), encoding="utf-8")
    return reg_path


def _start_server(registry_path: Path, runtime_root: Path):
    from loopx.chat.runtime import ChatRuntimeController

    store = ChatSessionStore(runtime_root)
    controller = ChatRuntimeController(store=store, codex_bin="codex")
    server = chat_server.ChatHTTPServer(("127.0.0.1", 0), chat_server.ChatRequestHandler)
    server.verbose = False
    server.registry_path = registry_path
    server.runtime_root_override = runtime_root
    server.chat_store = store
    server.runtime_controller = controller
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def post(body: dict[str, object], *, origin: str | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            headers = {
                "Content-Type": "application/json",
                "Origin": origin or f"http://127.0.0.1:{server.server_port}",
            }
            conn.request("POST", chat_server.CHAT_GOAL_AGENTS_PATH, body=json.dumps(body), headers=headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def close():
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        controller.close()

    return post, close


def test_register_goal_agent_single_project_registry_and_collision(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    runtime_root = tmp_path / "runtime"
    reg_path = _write_project_registry(repo, "demo-goal", ["writer"])
    post, close = _start_server(reg_path, runtime_root)
    try:
        status, payload = post({"goal_id": "demo-goal", "agent_id": "Bench-Pi"})
        assert status == 201, payload
        assert payload == {
            "ok": True,
            "schema_version": "loopx_chat_goal_agent_register_v1",
            "goal_id": "demo-goal",
            "agent_id": "bench-pi",
            "registered_agents": ["writer", "bench-pi"],
            "changed": True,
            "written": True,
        }
        reloaded = load_registry(reg_path)
        goal = registry_goals(reloaded)[0]
        assert goal["coordination"]["registered_agents"] == ["writer", "bench-pi"]
        assert goal["coordination"]["agent_model"] == "peer_v1"

        # Duplicate with default require_new=True fails closed with 409.
        dup_status, dup_payload = post({"goal_id": "demo-goal", "agent_id": "bench-pi"})
        assert dup_status == 409, dup_payload
        assert dup_payload["ok"] is False
        assert dup_payload["error_kind"] == "agent_identity_already_registered"
        assert dup_payload["registered_agents"] == ["writer", "bench-pi"]

        # Duplicate with require_new=False is idempotent 200 without writing.
        idem_status, idem_payload = post({"goal_id": "demo-goal", "agent_id": "bench-pi", "require_new": False})
        assert idem_status == 200, idem_payload
        assert idem_payload["ok"] is True
        assert idem_payload["changed"] is False
        assert idem_payload["written"] is False
    finally:
        close()


@pytest.mark.parametrize("separate_chat_store", [False, True])
def test_register_goal_agent_routes_global_registry_to_source_and_syncs(
    tmp_path: Path, separate_chat_store: bool,
) -> None:
    repo = tmp_path / "repo"
    runtime_root = tmp_path / "runtime"
    source_reg = _write_project_registry(repo, "shared-goal", ["owner-a"])
    sync_result = sync_project_registry_to_global(
        registry_path=source_reg,
        runtime_root_override=str(runtime_root),
        goal_id="shared-goal",
        dry_run=False,
    )
    assert sync_result["ok"] is True
    global_reg = runtime_root / "registry.global.json"
    assert global_reg.exists()

    chat_root = tmp_path / "chat" if separate_chat_store else runtime_root
    if separate_chat_store:
        chat_root.mkdir()
        sibling = chat_root / global_reg.name
        sibling.write_bytes(global_reg.read_bytes())
        prior = sibling.read_bytes()
    post, close = _start_server(global_reg, chat_root)
    try:
        status, payload = post({"goal_id": "shared-goal", "agent_id": "pi-worker"})
        assert status == 201, payload
        assert payload["agent_id"] == "pi-worker"
        assert payload["registered_agents"] == ["owner-a", "pi-worker"]

        source_goal = registry_goals(load_registry(source_reg))[0]
        global_goal = registry_goals(load_registry(global_reg))[0]
        assert source_goal["coordination"]["registered_agents"] == ["owner-a", "pi-worker"]
        assert global_goal["coordination"]["registered_agents"] == ["owner-a", "pi-worker"]
        if separate_chat_store:
            assert sibling.read_bytes() == prior
    finally:
        close()


@pytest.mark.parametrize(
    ("body", "expected_status"),
    [
        ({"goal_id": "demo-goal", "agent_id": "../escape"}, 400),
        ({"goal_id": "demo-goal", "agent_id": "123-starts-digit"}, 400),
        ({"goal_id": "demo-goal", "agent_id": "a,b"}, 400),
        ({"goal_id": "demo-goal", "agent_id": "   "}, 400),
        ({"goal_id": "demo-goal", "agent_id": "valid-agent", "extra": 1}, 400),
        ({"goal_id": "missing-goal", "agent_id": "valid-agent"}, 400),
    ],
)
def test_register_goal_agent_validation_and_origin_guards(
    tmp_path: Path, body: dict[str, object], expected_status: int
) -> None:
    repo = tmp_path / "repo"
    runtime_root = tmp_path / "runtime"
    reg_path = _write_project_registry(repo, "demo-goal", [])
    post, close = _start_server(reg_path, runtime_root)
    try:
        status, payload = post(body)
        assert status == expected_status, payload
        assert payload["ok"] is False

        # Non-loopback origin must be rejected with 403.
        bad_origin_status, _ = post({"goal_id": "demo-goal", "agent_id": "valid-agent"}, origin="https://evil.example")
        assert bad_origin_status == 403
    finally:
        close()


@pytest.mark.parametrize("route", ["project", "project_with_projection", "global"])
def test_registration_uses_bound_runtime_when_defaults_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str,
) -> None:
    from loopx import paths

    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", tmp_path / "current")
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", tmp_path / "legacy")
    defaults = [paths.global_registry_path(root) for root in (
        paths.DEFAULT_RUNTIME_ROOT, paths.LEGACY_RUNTIME_ROOT,
    )]
    for path in defaults:
        path.parent.mkdir()
        path.write_text('{"goals":[]}', encoding="utf-8")
    assert paths.default_runtime_route()["status"] == "conflict"

    source = _write_project_registry(tmp_path / "repo", "demo", [])
    runtime = tmp_path / "bound"
    projection = paths.global_registry_path(runtime)
    if route != "project":
        assert sync_project_registry_to_global(
            registry_path=source, runtime_root_override=str(runtime), goal_id="demo",
        )["ok"]
    post, close = _start_server(projection if route == "global" else source, runtime)
    try:
        status, payload = post({"goal_id": "demo", "agent_id": "editor"})
        assert status == 201, payload
        assert payload["registered_agents"] == ["editor"]
    finally:
        close()

    for path in ([source] if route == "project" else [source, projection]):
        goal = registry_goals(load_registry(path))[0]
        assert goal["coordination"]["registered_agents"] == ["editor"]
    assert projection.exists() == (route != "project")
    assert all(path.read_text(encoding="utf-8") == '{"goals":[]}' for path in defaults)
    with pytest.raises(ValueError):
        paths.select_default_runtime_root()


@pytest.mark.parametrize("damage", ["missing", "unreadable", "other_goal"])
def test_agent_registration_never_writes_an_unowned_projection(
    tmp_path: Path, damage: str,
) -> None:
    runtime = tmp_path / "bound"
    source = _write_project_registry(tmp_path / "project", "demo", ["writer"])
    assert sync_project_registry_to_global(
        registry_path=source, runtime_root_override=str(runtime), goal_id="demo",
    )["ok"]
    projection = runtime / "registry.global.json"
    if damage == "missing":
        contents = json.loads(projection.read_text(encoding="utf-8"))
        del contents["goals"][0]["source_registry"]
        projection.write_text(json.dumps(contents), encoding="utf-8")
    elif damage == "other_goal":
        contents = json.loads(source.read_text(encoding="utf-8"))
        contents["goals"][0]["id"] = "other"
        source.write_text(json.dumps(contents), encoding="utf-8")
    else:
        source.write_text("{", encoding="utf-8")
    before = (source.read_bytes(), projection.read_bytes())
    post, close = _start_server(projection, runtime)
    try:
        status, payload = post({"goal_id": "demo", "agent_id": "editor"})
        assert status == 400 and payload.get("ok") is not True
    finally:
        close()
    assert (source.read_bytes(), projection.read_bytes()) == before


@pytest.mark.parametrize("projection", [False, True])
@pytest.mark.parametrize("stop_at_lock", [False, True])
def test_registration_requires_live_source_activation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, projection: bool, stop_at_lock: bool,
) -> None:
    from loopx.cli_commands import registry_admin
    from loopx.control_plane.goals.activation import build_goal_activation

    runtime = tmp_path / "runtime"
    source = _write_project_registry(tmp_path / "project", "demo", ["writer"])
    original = source.read_bytes()
    registry = source
    if projection:
        assert sync_project_registry_to_global(
            registry_path=source, runtime_root_override=str(runtime), goal_id="demo",
        )["ok"]
        registry = runtime / "registry.global.json"
    view = registry.read_bytes()
    document = json.loads(original)
    document["goals"][0]["activation"] = build_goal_activation(
        state="stopped", updated_at="2026-01-01T00:00:00Z", reason="Owner stopped the Goal",
    )
    stopped = json.dumps(document).encode()
    post, close = _start_server(registry, runtime)
    try:
        if stop_at_lock:
            # The source stopped after the open-form read, while registration was waiting for its writer lock.
            transaction = registry_admin.project_registry_transaction

            def stop_before_lock(*args, **kwargs):
                source.write_bytes(stopped)
                return transaction(*args, **kwargs)

            monkeypatch.setattr(registry_admin, "project_registry_transaction", stop_before_lock)
        else:
            source.write_bytes(stopped)
        status, payload = post({"goal_id": "demo", "agent_id": "editor", "require_new": not projection})
        assert status == 409, payload
        assert payload["error_kind"] == "goal_stopped"
        assert payload["registered_agents"] == ["writer"]
        assert source.read_bytes() == stopped
        if projection:
            assert registry.read_bytes() == view
    finally:
        close()


def test_exact_managed_open_projects_one_verified_history_and_rechecks_registration(tmp_path, monkeypatch):
    from loopx.chat.runtime import ChatRuntimeController

    registry = tmp_path / "registry.json"
    goal = {"id": "book", "repo": str(tmp_path.resolve()), "status": "active",
            "goal_instance_id": "edition", "coordination": {"registered_agents": ["editor", "peer"]}}
    registry.write_text(json.dumps({"goals": [goal]}))
    store = ChatSessionStore(tmp_path)
    sid = "received"
    store.create_session(session_id=sid, goal_id="book", goal_instance_id="edition", agent_id="codex",
                         adapter_kind="codex_app_server", managed_agent_id="editor", channel_id="agent.editor",
                         upstream_thread_id="example", managed_workspace_path=goal["repo"])
    for i in range(43):
        store.append_message(sid, role="agent", text=f"Chapter {i}")
    base = "/api/chat/sessions?goal_id=book&managed_agent_id=editor"
    target = base + "&session_id=" + sid
    controller = ChatRuntimeController(store=store, codex_bin="codex")
    with chat_server.ChatHTTPServer(("127.0.0.1", 0), chat_server.ChatRequestHandler) as server:
        server.verbose = False
        server.chat_store, server.registry_path, server.runtime_controller = store, registry, controller
        server.runtime_root_override, server.selected_goal_id = tmp_path, "book"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def read(path, instance='"edition"', *, limit=None):
            conn = http.client.HTTPConnection(*server.server_address, timeout=10)
            try:
                headers = {} if instance is None else {"X-LoopX-Managed-History": instance}
                if limit is not None:
                    headers["X-LoopX-Managed-History-Limit"] = limit
                conn.request("GET", path, headers=headers)
                res = conn.getresponse()
                return res.status, json.loads(res.read())
            finally:
                conn.close()

        try:
            status, plain = read("/api/chat/sessions/" + sid, None)
            assert status == 200 and len(plain["messages"]) == 43
            assert "history" not in read(base)[1]
            assert "history" not in read(base, limit="20")[1]
            monkeypatch.setattr(store, "list_sessions", lambda **_: pytest.fail("enumerated siblings"))
            status, directory = read(target, None)
            assert status == 200 and "history" not in directory
            status, combined = read(target)
            assert status == 200 and combined.pop("history") == plain and combined == directory
            # No scope escalation from the tail preference alone. Only the
            # selected, registered conversation can request a first page.
            assert read(target, None, limit="20") == (200, directory)
            page_path = f"/api/chat/sessions/{sid}?message_limit=20&message_order=tail"
            # Between admission and the journal read, an idle receiver has
            # no execution to recover and needs no further metadata RPC.
            from loopx.capabilities.native_chat import steward_managed_mode as managed
            with (patch.object(store, "_tx", wraps=store._tx) as calls,
                  patch.object(managed, "registered_managed_session_identity",
                               wraps=managed.registered_managed_session_identity) as registrations):
                status, opened = read(target, limit="20")
            assert [c.kwargs["session"]["session_id"] for c in registrations.call_args_list] == [sid, sid]
            ops = [call.args[0] for call in calls.call_args_list]
            assert ops[:ops.index("session.snapshot")].count("session.load") == 1
            assert "session.load" in ops[ops.index("session.snapshot") + 1:]
            page = opened.pop("history")
            assert status == 200 and opened == directory and page == read(page_path, None)[1]
            assert page["messages"] == plain["messages"][-20:]
            assert page["message_page"]["total"] == 43
            from urllib.parse import urlencode
            cursor = page["message_page"]["prev_cursor"]
            assert cursor
            earlier = read(page_path + "&" + urlencode({"message_cursor": cursor}), None)[1]
            assert earlier["messages"] == plain["messages"][-40:-20]
            # Only this controller's exact unfinished worker may skip a recovery probe.
            # Snapshot and post-read registration still run even while it owns the Turn.
            with monkeypatch.context() as live:
                store.update_session(sid, status="busy", active_turn_id="inflight")
                owner = threading.Event()
                live.setitem(controller.turn_done_events, (sid, "inflight"), owner)
                with (patch.object(store, "_tx", wraps=store._tx) as calls,
                      patch.object(controller, "recover_exited_turn", wraps=controller.recover_exited_turn) as reconcile):
                    status, busy = read(target, limit="20")
                assert status == 200 and busy["history"]["messages"] == page["messages"]
                assert busy["history"]["session"]["active_turn_id"] == "inflight"
                ops = [call.args[0] for call in calls.call_args_list]
                assert ops[:ops.index("session.snapshot")].count("session.load") == 1
                assert "session.load" in ops[ops.index("session.snapshot") + 1:]
                reconcile.assert_not_called()
                owner.set()
                live.setitem(controller.turn_done_events, ("another", "inflight"), threading.Event())
                live.setitem(controller.turn_done_events, (sid, "another"), threading.Event())
                with patch.object(controller, "recover_exited_turn") as reconcile:
                    assert read(target, limit="20")[0] == 200
                    reconcile.assert_called_once_with(sid)
            # A busy receiver without a local worker still runs recovery. Its result, not the
            # directory's earlier state, must supply the visible snapshot.
            with monkeypatch.context() as recovery:
                recovered = []

                def finish_turn(key):
                    recovered.append(key)
                    store.update_session(key, status="ready", active_turn_id=None)

                store.update_session(sid, status="busy", active_turn_id="inflight")
                recovery.setattr(controller, "recover_exited_turn", finish_turn)
                status, active = read(target, limit="20")
                assert status == 200 and recovered == [sid]
                assert active["history"]["session"]["active_turn_id"] is None
                assert active["history"]["messages"] == page["messages"]

            original = store.session_snapshot
            # A subscription handoff after projection must not return the
            # first receiver's messages even if Goal membership is unchanged.
            with monkeypatch.context() as handoff:
                load = store.load_session

                def switch_after_snapshot(*args, **kwargs):
                    result = original(*args, **kwargs)
                    handoff.setattr(store, "load_session", lambda key: {
                        **load(key), "managed_subscription": {"slot": "other"},
                    })
                    return result

                handoff.setattr(store, "session_snapshot", switch_after_snapshot)
                status, denied = read(target, limit="20")
                assert status == 409 and "Chapter" not in json.dumps(denied)

            projections = []

            def revoke(*args, **kwargs):
                projections.append(args[0])
                result = original(*args, **kwargs)
                goal["coordination"]["registered_agents"] = ["peer"]
                registry.write_text(json.dumps({"goals": [goal]}))
                return result

            monkeypatch.setattr(store, "session_snapshot", revoke)
            for limit in ("", "0", "201", "20, 21", "twenty"):
                status, denied = read(target, limit=limit)
                assert status == 409 and "Chapter" not in json.dumps(denied)
            for path, instance in ((target, '"old"'), (target, 'null'), (target.replace("editor", "peer"), '"edition"'),
                                   (target.replace(sid, "missing"), '"edition"'), (target + "&session_id=other", '"edition"')):
                status, denied = read(path, instance, limit="20")
                assert status in (400, 409) and "Chapter" not in json.dumps(denied)
            assert projections == []
            for _ in range(2):
                status, denied = read(target, limit="20")
                assert status == 409 and "Chapter" not in json.dumps(denied)
            assert projections == [sid]
        finally:
            server.shutdown()
            thread.join(timeout=5)
            controller.close()


@pytest.mark.parametrize("separate_chat_store", [False, True])
def test_register_goal_agent_on_global_native_chat_created_goal_and_open_second_slot(
    tmp_path: Path, separate_chat_store: bool,
) -> None:
    from loopx.bootstrap import bootstrap_project
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.configure_goal import configure_goal

    repo = tmp_path / "repo"
    repo.mkdir()
    # Unrelated project-owned Goal in repo/.loopx/registry.json must not block
    # a distinct global-owned Goal created via `loopx chat --global-registry`.
    _write_project_registry(repo, "unrelated-project-goal", ["codex"])

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    global_reg = runtime / "registry.global.json"
    global_reg.write_text(
        json.dumps({"schema_version": "loopx_registry_v1", "registry_role": "global-local", "goals": []}),
        encoding="utf-8",
    )
    boot = bootstrap_project(
        project=repo,
        creation_operation_id="proposal-global-chat-goal",
        registry_path=global_reg,
        runtime_root=runtime,
        goal_id="goal-global-native",
        objective="Verify global-native Goal managed member expansion",
        domain="project-goal-control-plane",
        role="primary",
        parent_goal_id=None,
        state_file=None,
        goal_doc=None,
        adapter_kind="generic_project_goal_v0",
        adapter_status="connected",
        display_name="Global Native Chat Goal",
        next_probe=None,
        spawn_allowed=False,
        max_children=0,
        allowed_domains=[],
        write_scope=[],
        preserve_todos=True,
        force=False,
        dry_run=False,
        sync_global=False,
    )
    assert boot["ok"] is True, boot
    configure_goal(
        registry_path=global_reg,
        goal_id="goal-global-native",
        registered_agents=["agy-cli", "claude-code"],
        execute=True,
    )

    chat_root = tmp_path / "chat" if separate_chat_store else runtime
    if separate_chat_store:
        chat_root.mkdir()
        sibling = chat_root / global_reg.name
        sibling.write_bytes(global_reg.read_bytes())
        sibling_before = sibling.read_bytes()

    store = ChatSessionStore(chat_root)
    controller = ChatRuntimeController(store=store, codex_bin="codex")
    with chat_server.ChatHTTPServer(("127.0.0.1", 0), chat_server.ChatRequestHandler) as server:
        server.verbose = False
        server.registry_path = global_reg
        server.runtime_root_override = chat_root
        server.chat_store = store
        server.runtime_controller = controller
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request_json(method: str, path: str, body: dict[str, object] | None = None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                headers = {"Origin": f"http://127.0.0.1:{server.server_port}"}
                raw = None
                if body is not None:
                    headers["Content-Type"] = "application/json"
                    raw = json.dumps(body)
                conn.request(method, path, body=raw, headers=headers)
                resp = conn.getresponse()
                return resp.status, json.loads(resp.read())
            finally:
                conn.close()

        try:
            status, payload = request_json(
                "POST",
                chat_server.CHAT_GOAL_AGENTS_PATH,
                {"goal_id": "goal-global-native", "agent_id": "agy-cli-2", "require_new": True},
            )
            assert status == 201, payload
            assert payload["ok"] is True
            assert payload["agent_id"] == "agy-cli-2"
            assert payload["registered_agents"] == ["agy-cli", "claude-code", "agy-cli-2"]

            stored_goal = next(
                item for item in registry_goals(load_registry(global_reg))
                if item.get("id") == "goal-global-native"
            )
            assert stored_goal["coordination"]["registered_agents"] == [
                "agy-cli",
                "claude-code",
                "agy-cli-2",
            ]
            assert not stored_goal.get("source_registry")
            assert "synced_at" not in stored_goal
            assert "authority_source_count" not in stored_goal
            if separate_chat_store:
                assert sibling.read_bytes() == sibling_before

            dir_status, directory = request_json(
                "GET",
                "/api/chat/sessions?goal_id=goal-global-native&managed_agent_id=agy-cli-2",
            )
            assert dir_status == 200, directory
            assert directory["ok"] is True
            assert directory["goal_id"] == "goal-global-native"
            assert directory["managed_agent_id"] == "agy-cli-2"
            assert directory["sessions"] == []
        finally:
            server.shutdown()
            thread.join(timeout=5)
            controller.close()


def test_agent_registration_rejects_unlinked_global_copy_when_repo_registry_owns_same_goal(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    runtime = tmp_path / "runtime"
    source = _write_project_registry(repo, "split-goal", ["writer"])
    runtime.mkdir()
    global_reg = runtime / "registry.global.json"
    # Even without synced_at/authority_source_count markers, an unlinked copy of a
    # Goal already present in repo/.loopx/registry.json must fail closed.
    global_reg.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v1",
                "registry_role": "global-local",
                "goals": [
                    {
                        "id": "split-goal",
                        "title": "Split Goal",
                        "repo": str(repo),
                        "coordination": {"agent_model": "peer_v1", "registered_agents": ["writer"]},
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    before = (source.read_bytes(), global_reg.read_bytes())
    post, close = _start_server(global_reg, runtime)
    try:
        status, payload = post({"goal_id": "split-goal", "agent_id": "editor"})
        assert status == 400 and payload.get("ok") is not True
    finally:
        close()
    assert (source.read_bytes(), global_reg.read_bytes()) == before

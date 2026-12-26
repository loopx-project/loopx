import json
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.request import urlopen
from urllib.request import Request
from urllib.error import HTTPError

import pytest

from loopx.chat.completed_todos import (
    _verify_goal_result_page,
    completed_todo_rows,
)
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.control_plane.status.history_pages import CompletedTodoPages
from loopx.control_plane.todos.contract import encode_metadata_value
from tests.control_plane.canonical_authority_fixture import (
    advance_canonical_fixture_authority,
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="chat-completed-todos-"):
        yield


def test_history_uses_the_same_readback_owner_through_the_compatibility_facade():
    from loopx.control_plane.todos.list_readback import list_goal_todos as readback
    from loopx.todos import list_goal_todos as facade

    assert facade is readback


def test_completed_history_keeps_unknown_timestamp_fallbacks_after_dated_rows():
    timestamps = [
        ("todo_missing", None),
        ("todo_opaque_a", "legacy-a"),
        ("todo_earliest", "0001-01-01T00:00:00Z"),
        ("todo_opaque_b", "legacy-b"),
    ]
    rows = [
        {"todo_id": todo_id, "completed_at": stamp, "done": True, "status": "done"}
        for todo_id, stamp in timestamps
    ]

    ordered = completed_todo_rows({"todos": rows})

    assert [row["todo_id"] for row in ordered] == [
        "todo_earliest", "todo_opaque_b", "todo_opaque_a", "todo_missing",
    ]


def test_snapshot_pagination_is_bounded_and_stable():
    pages = CompletedTodoPages()
    rows = [{"todo_id": f"todo_{index}"} for index in range(4087)]
    calls = []
    def load():
        calls.append(True)
        return list(rows)
    result = pages.page(scope=("goal", "all"), cursor="", load=load)
    found = list(result["items"])
    rows.insert(0, {"todo_id": "todo_new"})
    while result["next_cursor"]:
        assert len(result["items"]) <= 40
        result = pages.page(scope=("goal", "all"), cursor=result["next_cursor"], load=load)
        found.extend(result["items"])
    assert len(found) == len({row["todo_id"] for row in found}) == 4087
    assert len(calls) == 1


def test_cursor_scope_expiry_and_capacity():
    pages = CompletedTodoPages()

    def load():
        return [{}] * 41

    cursor = pages.page(scope="a", cursor="", load=load)["next_cursor"]
    with pytest.raises(ValueError, match="expired"):
        pages.page(scope="b", cursor=cursor, load=load)
    for index in range(9):
        pages.page(scope=index, cursor="", load=load)
    assert len(pages._snapshots) == 8
    with pytest.raises(ValueError, match="expired"):
        pages.page(scope="a", cursor=cursor, load=load)
    cursor = pages.page(scope="a", cursor="", load=load)["next_cursor"]
    pages.ttl_seconds = 0
    with pytest.raises(ValueError, match="expired"):
        pages.page(scope="a", cursor=cursor, load=load)


def test_snapshot_byte_budget_is_enforced():
    pages = CompletedTodoPages()
    pages.max_cache_bytes = 10
    with pytest.raises(ValueError, match="too_large"):
        pages.page(scope="a", cursor="", load=lambda: [{"text": "x" * 100}])
    assert not pages._snapshots


@pytest.mark.parametrize("cached", [False, True])
def test_slow_history_load_does_not_block_another_goal(cached):
    pages = CompletedTodoPages()
    rows = [{"todo_id": f"todo_ready_{index}"} for index in range(85)]
    cursor = pages.page(scope="ready", cursor="", load=lambda: rows)["next_cursor"] if cached else ""
    loading, release = threading.Event(), threading.Event()

    def slow_load():
        loading.set()
        assert release.wait(10), "The blocked history read was not released"
        return [{"todo_id": "todo_slow"}]

    with ThreadPoolExecutor(max_workers=2) as workers:
        slow = workers.submit(pages.page, scope="slow", cursor="", load=slow_load)
        try:
            assert loading.wait(2)
            ready = workers.submit(pages.page, scope="ready", cursor=cursor, load=lambda: rows)
            page = ready.result(timeout=2)
            assert page["items"] == (rows[40:80] if cached else rows[:40])
            assert page["total"] == 85
            assert not slow.done(), "The independent page must finish before the slow read"
        finally:
            release.set()
        assert slow.result(timeout=2)["items"] == [{"todo_id": "todo_slow"}]


@pytest.mark.parametrize("budget", ["snapshots", "bytes"])
def test_concurrent_history_publication_keeps_cache_bounded(budget):
    pages = CompletedTodoPages()
    pages.max_snapshots = 2 if budget == "snapshots" else 8
    pages.max_cache_bytes = 6000 if budget == "bytes" else 16 * 1024 * 1024
    loading = threading.Barrier(4)

    def first_page(index):
        rows = [{"todo_id": f"todo_{index}_{number}", "text": "r" * 80} for number in range(41)]

        def load():
            loading.wait(timeout=5)
            return rows

        page = pages.page(scope=index, cursor="", load=load)
        assert page["items"] == rows[:40] and page["total"] == 41
        return page["next_cursor"]

    with ThreadPoolExecutor(max_workers=4) as workers:
        cursors = list(workers.map(first_page, range(4)))
    retained = 0
    for index, cursor in enumerate(cursors):
        try:
            page = pages.page(scope=index, cursor=cursor, load=lambda: pytest.fail("Cached pages must not reload"))
        except ValueError as exc:
            assert str(exc) == "history_cursor_expired"
        else:
            assert page["items"][0]["todo_id"] == f"todo_{index}_40"
            retained += 1
    assert retained == (1 if budget == "bytes" else 2)


def test_snapshot_expiry_starts_when_loading_finishes(monkeypatch):
    pages = CompletedTodoPages()
    pages.ttl_seconds = 1
    clock = [0]
    monkeypatch.setattr("loopx.control_plane.status.history_pages.monotonic", lambda: clock[0])
    rows = [{"todo_id": f"todo_{index}"} for index in range(41)]

    def load():
        clock[0] = 2
        return rows

    cursor = pages.page(scope="goal", cursor="", load=load)["next_cursor"]
    assert pages.page(scope="goal", cursor=cursor, load=load)["items"] == rows[40:]
    clock[0] = 3
    with pytest.raises(ValueError, match="history_cursor_expired"):
        pages.page(scope="goal", cursor=cursor, load=load)


def test_goal_report_verification_is_bounded_by_requested_page(monkeypatch):
    calls = []
    def read(**kwargs):
        calls.append(kwargs["todo_id"])
        return {"result": {"sha256": "a" * 64, "producer_agent_id": "lead",
                           "content_type": "text/markdown", "size_bytes": 12}}
    monkeypatch.setattr("loopx.control_plane.todos.completion_result.read_completion_result", read)
    pages = CompletedTodoPages()
    rows = [{"todo_id": f"todo_report_{index}", "title": "Report",
             "sha256": "a" * 64, "producer_agent_id": "lead", "completed_at": None}
            for index in range(85)]
    first = pages.page(scope=("accepted_goal_results", "goal"), cursor="", load=lambda: rows)
    verified = _verify_goal_result_page(page=first, registry_path=None, runtime_root=None, goal_id="goal")
    assert len(verified["items"]) == len(calls) == 40
    assert verified["next_cursor"]
    assert verified["unavailable_count"] == 0
    assert verified["unavailable_todo_ids"] == []


def test_goal_report_page_names_unavailable_rows_instead_of_hiding_the_rest(monkeypatch):
    def read(**kwargs):
        if kwargs["todo_id"] == "todo_report_stale":
            raise ValueError("completion result acceptance basis is stale")
        return {"result": {"sha256": "a" * 64, "producer_agent_id": "lead",
                           "content_type": "text/markdown", "size_bytes": 12}}
    monkeypatch.setattr("loopx.control_plane.todos.completion_result.read_completion_result", read)
    pages = CompletedTodoPages()
    rows = [{"todo_id": todo_id, "title": "Report", "sha256": "a" * 64,
             "producer_agent_id": "lead", "completed_at": None}
            for todo_id in ("todo_report_stale", "todo_report_planned")]
    page = pages.page(scope=("accepted_goal_results", "goal"), cursor="", load=lambda: rows)
    verified = _verify_goal_result_page(page=page, registry_path=None, runtime_root=None, goal_id="goal")
    # An unrelated unreadable report is named, not turned into a whole-page failure,
    # so a reader that only needs its own Todo ids can still resolve them.
    assert verified["unavailable_count"] == 1
    assert verified["unavailable_todo_ids"] == ["todo_report_stale"]
    assert [row["todo_id"] for row in verified["items"]] == ["todo_report_planned"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_chat_history_routes_sort_mixed_timestamps_and_keep_frozen_pages(
    tmp_path, monkeypatch, provider
):
    from pathlib import Path
    import subprocess
    import sys
    from urllib.parse import urlencode

    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.goals.acceptance import configure_goal_acceptance, inspect_goal_acceptance
    from loopx.control_plane.testing.canary_harness import write_fixture_registry
    from loopx.control_plane.todos.mutation_api import complete_goal_todo
    goal_id, agent_id = "history-goal", "agent-a"
    project, runtime, registry = tmp_path / "project", tmp_path / "runtime", tmp_path / "registry.json"
    project.mkdir()
    state = project / "state.md"
    state.write_text("# Synthetic history\n\n## Agent Todo\n\n## User Todo\n", encoding="utf-8")
    write_fixture_registry(
        project=project, runtime_root=runtime, registry_path=registry, goal_id=goal_id,
        domain="acceptance", adapter_kind="generic_project_goal_v0", state_file=str(state),
        registered_agents=[agent_id],
    )
    stamps = {
        "todo_whole": "2026-02-03T10:00:00Z",
        "todo_later": "2026-02-03T10:00:00.000001Z",
        "todo_offset_tie": "2026-02-03T18:00:00+08:00",
    }
    todo_ids = [*stamps, "todo_new"]
    todos = [
        {"schema_version": "todo_item_v0", "todo_id": todo_id, "role": "agent",
         "text": f"Synthetic result {index}", "status": "open", "done": False,
         "task_class": "advancement_task", "action_kind": "implement", "index": index + 1,
         "source_section": "Agent Todo", "archive_state": "active", "claimed_by": agent_id}
        for index, todo_id in enumerate(todo_ids)
    ]

    def projection(rows):
        return build_todo_runtime_shadow_projection(goal_id=goal_id, todos=rows, handoff_mode="soft_claim")

    initialize_canonical_authority(runtime, goal_id, projection(todos), state_path=state, provider=provider)
    acceptance_route = dict(registry_path=registry, goal_id=goal_id, runtime_root=str(runtime))
    configured = configure_goal_acceptance(
        **acceptance_route,
        expected_provider_revision=inspect_goal_acceptance(**acceptance_route)["provider_revision"],
        document={
            "scope": {"kind": "all_advancement"}, "objective": "Write accepted synthetic results",
            "non_goals": [],
            "criteria": [{"id": "result", "description": "The local result matches the fixture",
                          "validation_argv": [sys.executable, "-c",
                              "from pathlib import Path; assert Path('completion.md').read_text() == '# Synthetic result\\n'"],
                          "validation_timeout_seconds": 5}],
            "bindings": [{"todo_id": todo_id, "criterion_ids": ["result"]} for todo_id in todo_ids],
        }, execute=True,
    )
    assert configured["status"] == "applied", configured
    result_file = project / "completion.md"
    result_file.write_text("# Synthetic result\n", encoding="utf-8")

    def complete(todo_id, stamp):
        with monkeypatch.context() as clock:
            clock.setattr("loopx.control_plane.todos.provider_terminal_lifecycle.now_local", lambda: stamp)
            result = complete_goal_todo(
                registry_path=registry, goal_id=goal_id, todo_id=todo_id, agent_id=agent_id,
                runtime_root_arg=str(runtime), evidence="Validated synthetic result",
                completion_result_file=result_file, completion_validation_workspace_path=project,
            )
        assert result["ok"], result

    for todo_id, stamp in stamps.items():
        complete(todo_id, stamp)

    # Retain the real accepted artifacts and inject only historical timestamp encodings.
    provider_module = Path(__file__).resolve().parents[1] / "loopx/control_plane/coordination/local_authority_provider.ts"
    retained = json.loads(subprocess.check_output(
        ["node", "--no-warnings", "--experimental-strip-types", "--input-type=module", "-e",
         "const [module, root, goal] = process.argv.slice(1);"
         "const {openLocalAuthorityStore} = await import(module);"
         "const loaded = await (await openLocalAuthorityStore(root, goal)).loadAuthority();"
         "if (loaded.status !== 'loaded') throw new Error(loaded.status);"
         "process.stdout.write(JSON.stringify(loaded.head));",
         provider_module.as_uri(), str(runtime), goal_id],
        text=True, timeout=30,
    ))
    for row in retained["todos"]:
        if row["todo_id"] in stamps:
            row["completed_at"] = stamps[row["todo_id"]]
    retained["todo_read_model"] = projection(retained["todos"])["todo_read_model"]
    advance_canonical_fixture_authority(runtime, goal_id, retained, operation_id="fixture:mixed-completion-times")
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal_id)

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path, server.runtime_root_override, server.verbose = registry, runtime, False
    server.completed_todo_pages.page_size = 2
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        def read(route, cursor=""):
            query = urlencode({"goal_id": goal_id, "cursor": cursor})
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/chat/{route}?{query}", timeout=20) as response:
                return json.load(response)

        first = {route: read(route) for route in ("completed-todos", "goal-results")}
        after = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal_id)
        assert after == before
        complete("todo_new", "2026-02-03T11:00:00Z")
        for route, page in first.items():
            assert page["total"] == 3 and page["next_cursor"]
            assert [row["todo_id"] for row in page["items"]] == ["todo_later", "todo_whole"], route
            second = read(route, page["next_cursor"])
            assert second["total"] == 3 and second["next_cursor"] is None
            assert [row["todo_id"] for row in second["items"]] == ["todo_offset_tie"], route
            for row in page["items"] + second["items"]:
                assert row["completed_at"] == stamps[row["todo_id"]]
            fresh = read(route)
            assert fresh["total"] == 4
            assert [row["todo_id"] for row in fresh["items"]] == ["todo_new", "todo_later"], route
            if route == "goal-results":
                assert page["unavailable_count"] == second["unavailable_count"] == fresh["unavailable_count"] == 0
        _check_routed_reports(server, goal_id, registry, tmp_path, result_file, monkeypatch)
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


def _check_routed_reports(server, goal_id, registry, tmp_path, result_file, monkeypatch):
    from loopx.control_plane.todos import completion_result
    from loopx.global_registry import sync_project_registry_to_global

    directory = tmp_path / "directory"
    assert sync_project_registry_to_global(
        registry_path=registry, runtime_root_override=str(directory), goal_id=goal_id,
    )["ok"]
    index = directory / "registry.global.json"
    server.registry_path = index
    server.runtime_root_override = str(tmp_path / "separate-chat")
    endpoint = f"http://127.0.0.1:{server.server_port}/api/chat/goal-results"
    listing = f"{endpoint}?goal_id={goal_id}"
    detail = f"{endpoint}/todo_new?goal_id={goal_id}"

    def get(url):
        with urlopen(url, timeout=20) as response:
            assert response.headers["Cache-Control"] == "no-store"
            return json.load(response)

    def refused(url, status):
        with pytest.raises(HTTPError) as error:
            get(url)
        assert error.value.code == status
        assert b"Synthetic result" not in error.value.read()

    page = get(listing)
    assert page["total"] == 4 and page["items"][0]["todo_id"] == "todo_new"
    next_page = listing + "&cursor=" + page["next_cursor"]
    assert len(get(next_page)["items"]) == 2
    selected = detail + "&source_identity=" + page["source_identity"]
    assert get(selected)["text"] == result_file.read_text()
    refused(selected + "&source_identity=other", 409)
    refused(detail + "&source_identity=", 409)
    with pytest.raises(HTTPError) as denied:
        get(Request(listing, headers={"Origin": "https://unrelated.example"}))
    assert denied.value.code == 403

    # Same Goal, Todo, producer and bytes. Only the registered source changes.
    original = index.read_bytes()
    other = tmp_path / "other.json"
    other.write_bytes(registry.read_bytes())
    routed = json.loads(original)
    routed["goals"][0]["source_registry"] = str(other)
    changed = json.dumps(routed).encode()
    index.write_bytes(changed)
    assert get(listing)["source_identity"] != page["source_identity"]
    refused(next_page, 409)
    refused(selected, 409)

    read = completion_result.read_completion_result

    def change_after_verification(**kwargs):
        result = read(**kwargs)
        index.write_bytes(changed)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(completion_result, "read_completion_result", change_after_verification)
        for url, code in [(listing, 400), (selected, 409)]:
            index.write_bytes(original)
            refused(url, code)
            assert index.read_bytes() == changed
    other.unlink()
    refused(listing, 400)
    refused(detail, 409)
    index.write_bytes(original)
    assert get(selected)["text"] == result_file.read_text()


@pytest.mark.parametrize("count", [85, 4087])
@pytest.mark.parametrize("archived", [False, True])
def test_http_history_reads_full_retained_content_without_writes(tmp_path, count, archived):
    state = tmp_path / "active.md"
    text = f"Inspect {tmp_path}/results.txt " + " ".join(["complete task description"] * 25)
    evidence = f"Verified output at {tmp_path}/results.txt"
    state.write_text("# Synthetic Goal\n\n## Agent Todo\n" + "\n".join(
        f"- [x] {text}{index}\n  <!-- loopx:todo todo_id=todo_history_{index} status=done task_class=advancement_task note={encode_metadata_value(evidence)} -->" for index in range(count)
    ) + "\n\n## User Todo\n", encoding="utf-8")
    if archived:
        from loopx.control_plane.todos.completed_archive import archive_completed_todo_lines
        if count == 85:
            result = archive_completed_todo_lines(state.read_text().splitlines(), max_active_done=1)
            assert result["moved_count"] == count - 1
            state.write_text("\n".join(result["lines"]) + "\n", encoding="utf-8")
        else:
            # A pre-existing large archive tests history reads independently of
            # the archive writer's per-request batch budget.
            lines = state.read_text().splitlines()
            first = next(index for index, line in enumerate(lines) if line.startswith("- [x]"))
            lines.insert(first + 2, "\n## Completed Work Archive\n")
            state.write_text("\n".join(lines).replace("status=done ", "role=agent status=done "))
    registry = tmp_path / "registry.json"
    runtime = tmp_path / "runtime"
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{"id": "history-goal", "repo": str(tmp_path), "state_file": "active.md"}]}))
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.todos.active_state_todo_parser import parse_todo_source
    active, history, _ = parse_todo_source(state.read_text())
    rows = active["agent"] + history
    for row in rows:
        row["schema_version"] = "todo_item_v0"
    initialize_canonical_authority(runtime, "history-goal",
        build_todo_runtime_shadow_projection(goal_id="history-goal", todos=rows, handoff_mode="soft_claim"),
        state_path=state, provider="file")
    before = state.read_bytes()
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path = registry
    server.runtime_root_override = None
    server.verbose = False
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/api/chat/completed-todos?goal_id=history-goal"
        with urlopen(url) as response:
            page = json.load(response)
        assert page["total"] == count
        assert len(page["items"]) == 40
        assert page["next_cursor"]
        assert page["items"][0]["text"].startswith(text)
        assert len(page["items"][0]["text"]) > 600
        assert page["items"][0]["evidence"] == evidence
        with pytest.raises(HTTPError) as denied:
            urlopen(Request(url, headers={"Origin": "https://unrelated.example"}))
        assert denied.value.code == 403
        ids = [row["todo_id"] for row in page["items"]]
        assert all(row["text"] == text + row["todo_id"].removeprefix("todo_history_") for row in page["items"])
        from urllib.parse import quote
        while page["next_cursor"]:
            with urlopen(url + "&cursor=" + quote(page["next_cursor"])) as response:
                page = json.load(response)
            ids.extend(row["todo_id"] for row in page["items"])
            assert all(row["text"] == text + row["todo_id"].removeprefix("todo_history_") for row in page["items"])
        assert len(ids) == len(set(ids)) == count
        from loopx.todos import list_goal_todos
        active = list_goal_todos(registry_path=registry, goal_id="history-goal", role="agent", status="done")
        assert active["todo_count"] == (1 if archived else count)
        assert state.read_bytes() == before
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


@pytest.mark.parametrize(
    "provider,separate_chat_store",
    [("file", False), ("sqlite", True)],
    ids=["file-shared", "sqlite-separate"],
)
def test_canonical_history_includes_archives_without_widening_active_lists(tmp_path, monkeypatch, provider, separate_chat_store):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).parent / "control_plane"))
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
    from loopx.todos import list_goal_todos

    state = tmp_path / "state.md"
    state.write_text("# Synthetic Goal\n\n## Agent Todo\n\n## Completed Work Archive\n")
    runtime = tmp_path / "runtime"
    records = [
        {"schema_version": "todo_item_v0", "todo_id": f"todo_history_{index}",
         "index": index + 1, "role": "agent", "status": "done", "done": True,
         "text": f"Completed task {index}: " + " ".join(["Full retained task description"] * 20),
         "archive_state": "archive" if index < 84 else "active",
         "source_section": "Completed Work Archive" if index < 84 else "Agent Todo",
         "task_class": "advancement_task", "claimed_by": "agent-a" if index % 2 else "agent-b",
         "priority": "P2", "required_capabilities": ["local-fixture-capability"],
         "note": "Retain full evidence " + "verified " * 50,
         "completed_at": f"2026-01-{index % 28 + 1:02d}T00:00:00Z"}
        for index in range(85)
    ]
    records[0].update({
        "task_domain": "quality",
        "resume_when": "todo_done:todo_history_84",
        "completion_validation_sha256": "a" * 64,
        "completion_validation_revision": 3,
        "completion_validation_revision_history": [{
            "revision": 3, "previous_declaration_sha256": "b" * 64,
            "declaration_sha256": "a" * 64, "actor_agent_id": "agent-a",
            "revised_at": "2026-01-01T00:00:00Z",
        }],
    })
    records.extend([
        {**records[-1], "todo_id": "todo_monitor", "task_class": "continuous_monitor"},
        {**records[-1], "todo_id": "todo_open", "status": "open", "done": False},
        {**records[-1], "todo_id": "todo_deferred", "status": "deferred"},
        {**records[-1], "todo_id": "todo_user", "role": "user", "task_class": "user_action"},
    ])
    projection = build_todo_runtime_shadow_projection(goal_id="history-goal", todos=records, handoff_mode="soft_claim")
    initialize_canonical_authority(runtime, "history-goal", projection, state_path=state, provider=provider)
    # A canonical history reader must not fall back to a stale display file.
    state.unlink()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [
        {"id": "history-goal", "repo": str(tmp_path), "state_file": "state.md"}]}))
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="history-goal")
    active = list_goal_todos(registry_path=registry, goal_id="history-goal", role="agent", status="done")
    assert {row["todo_id"] for row in active["todos"]} == {"todo_history_84", "todo_monitor"}
    assert all(len(row["text"]) <= 500 and row["text"].endswith("…") for row in active["todos"])
    exact = list_goal_todos(registry_path=registry, goal_id="history-goal", todo_id="todo_history_0")
    assert exact["todo"]["archive_state"] == "archive"
    with pytest.raises(ValueError, match="requires role=agent and status=done"):
        list_goal_todos(registry_path=registry, goal_id="history-goal", read_scope="completed_history")
    with pytest.raises(ValueError, match="read_scope must be"):
        list_goal_todos(registry_path=registry, goal_id="history-goal", read_scope="unknown")
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path, server.runtime_root_override, server.verbose = (
        registry, tmp_path / "private-chat" if separate_chat_store else runtime, False
    )
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        from urllib.parse import quote
        base = f"http://127.0.0.1:{server.server_port}/api/chat/completed-todos?goal_id=history-goal"
        for suffix, expected in [("", 85), ("&agent_id=agent-a", 42)]:
            cursor, rows = "", []
            while True:
                with urlopen(base + suffix + "&cursor=" + quote(cursor)) as response:
                    page = json.load(response)
                assert page["total"] == expected
                assert len(page["items"]) <= 40
                rows.extend(page["items"])
                cursor = page["next_cursor"]
                if not cursor:
                    break
            assert len(rows) == len({row["todo_id"] for row in rows}) == expected
            assert all(row["evidence"] == records[0]["note"] for row in rows)
            assert all(row["priority"] == "P2" for row in rows)
            source_by_id = {record["todo_id"]: record for record in records}
            assert all(row["text"] == source_by_id[row["todo_id"]]["text"] for row in rows)
            assert all(row["completed_at"] == source_by_id[row["todo_id"]]["completed_at"] for row in rows)
            assert all(row["done"] is True and row["status"] == "done" for row in rows)
            # Existing inspector facts travel with their source, while private
            # execution declarations and capability metadata remain excluded.
            assert all("required_capabilities" not in row and "completion_validation" not in row for row in rows)
            if not suffix:
                detail = next(row for row in rows if row["todo_id"] == "todo_history_0")
                assert detail["task_domain"] == "quality"
                assert detail["resume_when"] == "todo_done:todo_history_84"
                assert detail["resume_ready"] is True
                assert detail["completion_validation_sha256"] == "a" * 64
                assert detail["completion_validation_revision"] == 3
                assert detail["completion_validation_revision_history"] == records[0]["completion_validation_revision_history"]
            if suffix:
                assert all(row["claimed_by"] == "agent-a" for row in rows)
        # Search the retained source, not just the first 40 displayed rows.
        def search(suffix):
            with urlopen(base + suffix) as response:
                return json.load(response)

        first = search("")
        assert "todo_history_0" not in {row["todo_id"] for row in first["items"]}
        for term in ("TODO_HISTORY_0", "  Completed TASK 0:  "):
            found = search("&q=" + quote(term))
            assert [row["todo_id"] for row in found["items"]] == ["todo_history_0"]
            assert found["total"] == 1 and found["next_cursor"] is None
            assert found["items"][0]["text"] == records[0]["text"]
        assert search("&q=todo_history_0&agent_id=agent-a")["total"] == 0
        assert search("&q=todo_history_0&agent_id=agent-b")["total"] == 1
        assert search("&q=Retain%20full%20evidence")["total"] == 0
        assert search("&q=no-such-task")["items"] == []
        matched = search("&q=COMPLETED%20TASK&agent_id=agent-a")
        assert matched["total"] == 42
        cursor = matched["next_cursor"]
        for suffix in ("&q=other&agent_id=agent-a", "&q=completed%20task", ""):
            with pytest.raises(HTTPError) as conflict:
                search(suffix + "&cursor=" + quote(cursor))
            assert conflict.value.code == 409
        last = search("&q=completed%20task&agent_id=agent-a&cursor=" + quote(cursor))
        assert len(last["items"]) == 2 and last["next_cursor"] is None
        assert search("&q=completed%20task&agent_id=agent-a&cursor=" + quote(cursor)) == last
        with pytest.raises(HTTPError) as invalid:
            search("&q=" + "x" * 257)
        assert invalid.value.code == 400
        assert search("&q=%20%20")["total"] == 85
        after = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="history-goal")
        assert after["provider_revision"] == before["provider_revision"]
        assert after["todos"] == before["todos"]
        assert not state.exists()
    finally:
        server.shutdown()
        server.server_close()
        worker.join()

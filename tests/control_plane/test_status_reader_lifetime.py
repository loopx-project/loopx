from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.chat.status_api import _run_status_singleflight


def test_status_singleflight_coalesces_concurrent_and_refreshes_sequential() -> None:
    server = SimpleNamespace()
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def producer() -> tuple[int, dict[str, object]]:
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5.0)
        return 200, {"ok": True, "call": calls}

    results: list[tuple[int, dict[str, object]]] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(_run_status_singleflight(server, ("goal-1",), producer))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    assert started.wait(timeout=5.0)
    time.sleep(0.05)
    release.set()
    for t in threads:
        t.join(timeout=5.0)

    assert not errors
    assert calls == 1
    assert len(results) == 5
    assert all(r == (200, {"ok": True, "call": 1}) for r in results)

    # Sequential request after completion runs fresh (zero TTL staleness).
    next_res = _run_status_singleflight(
        server,
        ("goal-1",),
        lambda: (200, {"ok": True, "call": 2}),
    )
    assert next_res == (200, {"ok": True, "call": 2})

    # Producer error propagates cleanly to all concurrent waiters and clears slot.
    err_started = threading.Event()
    err_release = threading.Event()

    def failing() -> tuple[int, dict[str, object]]:
        err_started.set()
        err_release.wait(timeout=5.0)
        raise RuntimeError("boom")

    caught: list[str] = []

    def fail_worker() -> None:
        try:
            _run_status_singleflight(server, ("goal-err",), failing)
        except RuntimeError as exc:
            caught.append(str(exc))

    fthreads = [threading.Thread(target=fail_worker) for _ in range(3)]
    for t in fthreads:
        t.start()
    assert err_started.wait(timeout=5.0)
    time.sleep(0.03)
    err_release.set()
    for t in fthreads:
        t.join(timeout=5.0)
    assert caught == ["boom", "boom", "boom"]
    assert _run_status_singleflight(server, ("goal-err",), lambda: (200, {"ok": True})) == (200, {"ok": True})


@pytest.fixture
def status_server(tmp_path: Path):
    from loopx.chat_server import ChatHTTPServer, ChatRequestHandler

    runtime = tmp_path / "runtime"
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "goal-alpha",
                        "repo": str(repo),
                        "state_file": str(repo / "ACTIVE_GOAL_STATE.md"),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path = registry
    server.runtime_root = runtime
    server.scan_roots = [repo]
    server.selected_goal_id = "goal-alpha"
    server.limit = 10
    server.verbose = False
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    try:
        yield server, base_url
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)


def test_status_singleflight_separates_default_and_explicit_goal_id_queries(
    status_server, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.request
    from loopx.chat import status_api

    _, base_url = status_server
    started = threading.Event()
    release = threading.Event()
    collect_calls = 0
    calls_lock = threading.Lock()

    def slow_collect_status(**kwargs: object) -> dict[str, object]:
        nonlocal collect_calls
        with calls_lock:
            collect_calls += 1
            first_call = collect_calls == 1
        if first_call:
            started.set()
            release.wait(timeout=5.0)
        return {
            "ok": True,
            "goal_filter": kwargs.get("goal_id"),
            "attention_queue": {"available": True, "item_count": 0, "items": []},
            "run_history": {"available": True, "goal_count": 0, "run_count": 0, "goals": []},
        }

    monkeypatch.setattr(status_api, "collect_status", slow_collect_status)

    def fetch_json(path: str) -> dict[str, object]:
        with urllib.request.urlopen(f"{base_url}{path}", timeout=5.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    responses: dict[str, dict[str, object]] = {}

    def fetch_default() -> None:
        responses["default"] = fetch_json("/status.json")

    def fetch_explicit() -> None:
        responses["explicit"] = fetch_json("/status.json?goal_id=goal-alpha")

    t_default = threading.Thread(target=fetch_default)
    t_explicit = threading.Thread(target=fetch_explicit)
    t_default.start()
    assert started.wait(timeout=5.0)
    t_explicit.start()
    time.sleep(0.05)
    release.set()
    t_default.join(timeout=5.0)
    t_explicit.join(timeout=5.0)

    standalone_explicit = fetch_json("/status.json?goal_id=goal-alpha")
    assert "workspace_registry_revision" not in responses["default"]
    assert responses["explicit"]["workspace_registry_revision"] == standalone_explicit["workspace_registry_revision"]
    assert isinstance(responses["explicit"]["workspace_registry_revision"], str)
    assert responses["explicit"]["workspace_registry_revision"]


@pytest.mark.parametrize("scenario", ["keep_peer", "reopen", "late"])
def test_goal_overview_reopen_with_disconnected_leader(
    status_server, monkeypatch: pytest.MonkeyPatch, scenario: str,
) -> None:
    from http.client import HTTPConnection
    from loopx.chat import status_api

    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority

    server, _ = status_server
    state = server.scan_roots[0] / "ACTIVE_GOAL_STATE.md"
    state.write_text("# Synthetic Goal\n\n## Agent Todo\n\n## User Todo\n", encoding="utf-8")
    initialize_canonical_authority(
        server.runtime_root, "goal-alpha",
        build_todo_runtime_shadow_projection(goal_id="goal-alpha", todos=[], handoff_mode="soft_claim"),
        state_path=state, provider="file",
    )
    path = "/status.json?goal_id=goal-alpha"
    started = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]
    calls = []
    collect = status_api.collect_status

    def gated_collect(**kwargs):
        i = len(calls)
        calls.append(i)
        started[i].set()
        assert release[i].wait(10)
        projection = collect(**kwargs)
        projection["attention_queue"]["items"] = [{"goal_id": "goal-alpha", "status": str(i)}]
        return projection

    monkeypatch.setattr(status_api, "collect_status", gated_collect)
    clients = []

    def request():
        client = HTTPConnection(*server.server_address, timeout=10)
        clients.append(client)
        client.request("GET", path)
        return client

    def response(client):
        with client.getresponse() as result:
            assert result.status == 200
            body = json.load(result)
            assert body["workspace_registry_revision"]
            return body["attention_queue"]["items"][0]["status"]

    def join_current():
        # Synchronize on the actual waiter, without guessing when HTTP dispatch runs.
        slot, = server._status_singleflight_slots.values()
        waiting = threading.Event()
        wait = slot.event.wait

        def observe_wait():
            waiting.set()
            return wait()

        with monkeypatch.context() as patch:
            patch.setattr(slot.event, "wait", observe_wait)
            client = request()
            assert waiting.wait(3)
        return client

    try:
        leader = request()
        assert started[0].wait(3)
        peer = join_current()
        leader.close()
        old, = server._status_singleflight_slots.values()
        if scenario == "keep_peer":
            reopened = join_current()
            release[0].set()
            assert response(peer) == response(reopened) == "0"
            assert calls == [0]
        else:
            peer.close()
            reopened = request()
            assert started[1].wait(3), "reopen blocked by abandoned readers"
            if scenario == "late":
                release[0].set()
                assert old.event.wait(8)
                another = join_current()
            release[1].set()
            assert response(reopened) == "1"
            if scenario == "late":
                assert response(another) == "1"
            else:
                assert not release[0].is_set()
            assert calls == [0, 1]
            release[0].set()
            assert old.event.wait(8)
    finally:
        for gate in release:
            gate.set()
        for client in clients:
            client.close()
        for slot in list(server._status_singleflight_slots.values()):
            slot.event.wait(8)


@pytest.mark.parametrize("fail_first", [False, True])
def test_workspace_polls_share_only_the_next_fresh_read(status_server, monkeypatch, fail_first):
    from concurrent.futures import ThreadPoolExecutor
    from http.client import HTTPConnection

    from loopx.chat import status_api

    server, _ = status_server
    server.selected_goal_id = None
    started, release = threading.Event(), threading.Event()
    reads = []
    revision = 1

    def collect(**kwargs):
        value = int(Path(kwargs["runtime_root_override"]).name)
        reads.append(value)
        if len(reads) == 1:
            started.set()
            assert release.wait(10)
            if fail_first:
                raise ValueError("unavailable")
        return {"ok": True, "observed": value}

    monkeypatch.setattr(status_api, "collect_status", collect)
    monkeypatch.setattr(status_api, "goal_read_runtime_root", lambda _: str(server.runtime_root / str(revision)))

    def fetch():
        conn = HTTPConnection(*server.server_address, timeout=15)
        try:
            conn.request("GET", "/status.json")
            with conn.getresponse() as result:
                return result.status, json.load(result).get("observed")
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        first = pool.submit(fetch)
        try:
            assert started.wait(5)
            waiting = [pool.submit(fetch) for _ in range(3)]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                with status_api._STATUS_SLOTS_LOCK:
                    slot, = server._status_singleflight_slots.values()
                    if slot.pending and len(slot.readers) == 3:
                        break
                time.sleep(.01)
            else:
                pytest.fail("refreshes failed to join the next workspace read")
            assert reads == [1]
            revision = 2
        finally:
            release.set()
        assert first.result() == ((500, None) if fail_first else (200, 1))
        assert [item.result() for item in waiting] == [(200, 2)] * 3
    revision = 3
    assert fetch() == (200, 3)
    assert reads == [1, 2, 3]


def test_workspace_worker_reads_each_revision_and_scoped_reads_stay_local(status_server, monkeypatch):
    from http.client import HTTPConnection
    from loopx.chat import status_api

    server, _ = status_server
    server.selected_goal_id = None
    reader = server.workspace_status_reader = status_api.WorkspaceStatusReader()
    registry = json.loads(server.registry_path.read_text())

    def fetch(query=""):
        conn = HTTPConnection(*server.server_address, timeout=60)
        try:
            conn.request("GET", "/status.json" + query)
            with conn.getresponse() as response:
                assert response.status == 200
                return json.load(response)
        finally:
            conn.close()

    # A spawned reader imports the real collector. The scoped handler must
    # remain independent even when a full-workspace worker already exists.
    monkeypatch.setattr(status_api, "collect_status", lambda **kw: {"scope": kw["goal_id"]})
    for name in ("First", "Updated"):
        registry["goals"][0]["display_name"] = name
        server.registry_path.write_text(json.dumps(registry))
        answer = fetch()
        assert [g["display_name"] for g in answer["run_history"]["goals"]] == [name]
        assert str(server.runtime_root) not in json.dumps(answer)
    assert fetch("?goal_id=goal-alpha")["scope"] == "goal-alpha"
    reader.close()
    with pytest.raises(RuntimeError, match="closed"):
        reader()


def test_workspace_worker_does_not_transport_private_exceptions(monkeypatch):
    from loopx.chat import status_api

    def unavailable(**_):
        raise status_api.LocalCoordinationAuthorityUnavailable(
            "private", code="canonical_authority_required", payload={"private": True},
        )

    monkeypatch.setattr(status_api, "collect_status", unavailable)
    assert status_api._workspace_projection({}) == (None, True)
    monkeypatch.setattr(status_api, "collect_status", lambda **_: 1 / 0)
    assert status_api._workspace_projection({}) == (None, False)


def test_workspace_close_releases_inflight_reads_and_bounds_backlog():
    from loopx.chat.status_api import WorkspaceStatusReader

    reader = WorkspaceStatusReader()
    try:
        pipes = [reader._acquire(), reader._acquire()]
        workers = list(reader._workers.values())
        with pytest.raises(RuntimeError, match="busy"):
            reader()
        assert all(worker.is_alive() for worker in workers)
    finally:
        reader.close()
    assert all(pipe.closed for pipe in pipes)
    assert all(not worker.is_alive() for worker in workers)


def test_workspace_index_reuse_requires_unchanged_bytes_and_detaches_results(status_server, monkeypatch):
    from loopx import history

    server, _ = status_server
    index = server.runtime_root / "goals/goal-alpha/runs/index.jsonl"
    index.parent.mkdir(parents=True, exist_ok=True)
    row = {"goal_id": "goal-alpha", "agent_id": "alpha", "generated_at": "2025-01-01T00:00:00Z",
           "extra": {"text": "first"}}
    index.write_text(json.dumps(row) + "\n")
    reads = []
    original = history.load_index_snapshot

    def counted(path, **kw):
        reads.append(path)
        return original(path, **kw)

    def fetch():
        return history.collect_history(
            registry_path=server.registry_path, runtime_root=server.runtime_root, goal_id=None,
            limit=1, index_observer=lambda *args: None,
        )["goals"][0]["latest_runs"]

    monkeypatch.setattr(history, "load_index_snapshot", counted)
    token = history.workspace_history_sources.set({})
    try:
        fetch()[0]["extra"]["text"] = "edited"
        assert fetch()[0]["extra"]["text"] == "first"
        assert reads == [index]
        index.write_text(index.read_text().replace("first", "other"))
        assert fetch()[0]["extra"]["text"] == "other"
        index.unlink()
        assert fetch() == []
    finally:
        history.workspace_history_sources.reset(token)


def test_workspace_reader_releases_an_index_that_outgrows_the_budget(tmp_path):
    from loopx import history

    path = tmp_path / "index.jsonl"
    source = history.TurnHistorySource()
    sources = {path: source}
    source.entry = history.TurnHistoryEntry(path, history.RunIndexSnapshot(
        records=[], raw_count=0, digest=None, source_revision=(1, 2, 257 * 1024**2, 3, 4),
    ))
    history.retain_workspace_source(sources, path, source)
    assert not sources


def test_workspace_pipe_preserves_large_fresh_results_and_rejects_damaged_bytes(monkeypatch):
    import zlib
    from loopx.chat import status_api

    payload = {"label": "更新", "history": []}
    monkeypatch.setattr(status_api, "collect_status", lambda **_: payload)
    reader = status_api.WorkspaceStatusReader()

    class Pipe:
        def send(self, options):
            self.result, self.upgrade = status_api._workspace_projection(options)

        def recv(self):
            return self.result, self.upgrade

    pipe = Pipe()
    reader._idle.append(pipe)
    assert reader() == payload
    assert isinstance(pipe.result, str)
    payload["history"] = [{"id": i, "text": "进度🌱" * 100} for i in range(500)]
    assert reader() == payload
    assert isinstance(pipe.result, bytes)
    assert len(pipe.result) < len(json.dumps(payload, ensure_ascii=False)) // 2
    payload["label"] = "下一轮"
    assert reader() == payload
    monkeypatch.setattr(pipe, "recv", lambda: (pipe.result[:-1], False))
    with pytest.raises(zlib.error):
        reader()

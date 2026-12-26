from __future__ import annotations

import json
from pathlib import Path
import subprocess

from loopx.control_plane.effect_runtime import effect_runtime_result


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def test_python_bridge_calls_ts_git_turn_snapshot_handlers(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "app.txt").write_text("line1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")

    base = effect_runtime_result("chat.turn.git_baseline", {"work_dir": str(repo)})
    assert isinstance(base, dict) and base.get("baseline") is not None

    (repo / "app.txt").write_text("line1\nline2\n", encoding="utf-8")
    res = effect_runtime_result("chat.turn.git_changes", {"baseline": base["baseline"]})
    changes = res.get("git_changes") if isinstance(res, dict) else None
    assert isinstance(changes, dict)
    assert changes["branch"] == "main"
    assert changes["total_files"] == 1
    assert changes["added"] == 1
    assert changes["removed"] == 0
    assert str(tmp_path) not in json.dumps(changes)


def test_runtime_captures_git_changes_from_adapter_session_work_dir(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.store import ChatSessionStore

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "app.txt").write_text("line1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")

    class _SessionOnlyWorkDirAdapter:
        upstream_thread_id = "codex-thread-fixture"

        def __init__(self, checkout: Path) -> None:
            # Mirrors CodexAppServerAdapter: checkout lives on adapter.session.work_dir, not adapter.work_dir.
            self.session = SimpleNamespace(work_dir=checkout)

        def healthcheck(self) -> bool:
            return True

        def start_turn(self, message: str, event_sink) -> dict[str, object]:
            del message
            event_sink("turn.started", {"upstream_turn_id": "turn-fixture"})
            (self.session.work_dir / "app.txt").write_text("line1\nline2-from-codex\n", encoding="utf-8")
            return {"message": "Updated app.txt."}

        def close_session(self) -> None:
            pass

    adapter = _SessionOnlyWorkDirAdapter(repo)
    assert not hasattr(adapter, "work_dir")
    assert adapter.session.work_dir == repo

    store = ChatSessionStore(tmp_path / "chat-store")
    session_id = store.create_session(
        goal_id="goal-fixture",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="codex-thread-fixture",
        upstream_mode="managed",
    )["session_id"]
    runtime = ChatRuntimeController(store=store, codex_bin="must-not-execute")
    monkeypatch.delenv("LOOPX_DISABLE_GIT_TURN_SNAPSHOT", raising=False)
    monkeypatch.setattr(runtime, "_ensure_adapter", lambda *a, **k: adapter)
    runtime.adapters[session_id] = adapter  # type: ignore[assignment]
    try:
        turn, created = runtime.submit_turn(
            session_id=session_id,
            client_turn_id="session-workdir-git-turn",
            message="edit app.txt",
            work_dir=repo,
            objective="verify git_changes capture",
        )
        assert created is True
        completed = runtime.wait_for_turn(session_id=session_id, turn_id=turn["turn_id"], timeout_sec=15)
        assert completed["status"] == "completed", completed

        agent_messages = [m for m in store.messages(session_id) if m["role"] == "agent"]
        assert len(agent_messages) == 1
        changes = agent_messages[0].get("git_changes")
        assert isinstance(changes, dict), agent_messages[0]
        assert changes["branch"] == "main"
        assert changes["total_files"] == 1
        assert changes["added"] == 1
        assert changes["removed"] == 0
        assert changes["files"][0]["path"] == "app.txt"

        events = store.events_after(session_id, turn["turn_id"], None)
        git_events = [e for e in events if e.get("kind") == "git.changes"]
        assert len(git_events) == 1, events
        assert git_events[0]["payload"]["files"][0]["path"] == "app.txt"
    finally:
        runtime.close()


def test_runtime_native_turn_branch_does_not_hit_unbound_git_baseline(tmp_path: Path, monkeypatch) -> None:
    from loopx.capabilities.native_chat.steward_turn import StewardTurnHost
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.store import ChatSessionStore

    class _StubAdapter:
        upstream_thread_id = "native-thread-fixture"

        def healthcheck(self) -> bool:
            return True

        def close_session(self) -> None:
            pass

    store = ChatSessionStore(tmp_path / "chat-store")
    session_id = store.create_session(
        goal_id="goal-fixture",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="native-thread-fixture",
        upstream_mode="managed",
    )["session_id"]
    turn, _ = store.create_turn(
        session_id,
        client_turn_id="native-branch-no-unbound",
        message="native check",
        origin="native_loopx",
    )
    store.update_turn(session_id, turn["turn_id"], loopx_request={"operation": "native_turn"})
    runtime = ChatRuntimeController(store=store, codex_bin="must-not-execute")
    adapter = _StubAdapter()
    monkeypatch.setattr(runtime, "_ensure_adapter", lambda *a, **k: adapter)
    monkeypatch.setattr(StewardTurnHost, "_admit", lambda self, *a, **k: {})
    monkeypatch.setattr(
        StewardTurnHost,
        "execute",
        lambda self, **k: {"message": "Native turn finished cleanly."},
    )
    runtime.adapters[session_id] = adapter  # type: ignore[assignment]
    try:
        runtime._run_turn(
            session_id=session_id,
            turn_id=turn["turn_id"],
            message="native check",
            attachments=[],
            adapter=adapter,  # type: ignore[arg-type]
            loopx_execution=False,
        )
        saved = store.load_turn(session_id, turn["turn_id"])
        assert saved is not None and saved["status"] == "completed", saved
        agent_messages = [m for m in store.messages(session_id) if m["role"] == "agent"]
        assert len(agent_messages) == 1
        assert "git_changes" not in agent_messages[0]
        events = store.events_after(session_id, turn["turn_id"], None)
        assert not any(e.get("kind") == "git.changes" for e in events)
    finally:
        runtime.close()


def test_runtime_ignores_empty_git_changes_dict(tmp_path: Path, monkeypatch) -> None:
    """Empty {} from chat.turn.git_changes must not attach git_changes or emit git.changes."""
    from types import SimpleNamespace

    import loopx.control_plane.effect_runtime as effect_runtime
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.store import ChatSessionStore

    class _NoopAdapter:
        upstream_thread_id = "empty-git-thread"

        def __init__(self, checkout: Path) -> None:
            self.session = SimpleNamespace(work_dir=checkout)

        def healthcheck(self) -> bool:
            return True

        def start_turn(self, message: str, event_sink) -> dict[str, object]:
            del message
            event_sink("turn.started", {"upstream_turn_id": "empty-git-turn"})
            return {"message": "Done with empty dict."}

        def close_session(self) -> None:
            pass

    store = ChatSessionStore(tmp_path / "chat-store")
    session_id = store.create_session(
        goal_id="goal-empty-git",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="empty-git-thread",
        upstream_mode="managed",
    )["session_id"]
    turn, _ = store.create_turn(
        session_id,
        client_turn_id="empty-git-turn",
        message="check empty dict",
        origin="web",
    )
    runtime = ChatRuntimeController(store=store, codex_bin="must-not-execute")
    adapter = _NoopAdapter(tmp_path)
    monkeypatch.delenv("LOOPX_DISABLE_GIT_TURN_SNAPSHOT", raising=False)
    monkeypatch.setattr(runtime, "_ensure_adapter", lambda *a, **k: adapter)
    orig_effect = effect_runtime.effect_runtime_result

    def fake_effect(method: str, params: dict, *args, **kwargs):
        if method == "chat.turn.git_baseline":
            return {"baseline": {"work_dir": str(tmp_path)}}
        if method == "chat.turn.git_changes":
            return {"git_changes": {}}
        return orig_effect(method, params, *args, **kwargs)

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", fake_effect)
    runtime.adapters[session_id] = adapter  # type: ignore[assignment]
    try:
        runtime._run_turn(
            session_id=session_id,
            turn_id=turn["turn_id"],
            message="check empty dict",
            attachments=[],
            adapter=adapter,  # type: ignore[arg-type]
            loopx_execution=False,
        )
        saved = store.load_turn(session_id, turn["turn_id"])
        assert saved is not None and saved["status"] == "completed", saved
        agent_messages = [m for m in store.messages(session_id) if m["role"] == "agent"]
        assert len(agent_messages) == 1
        assert "git_changes" not in agent_messages[0]
        events = store.events_after(session_id, turn["turn_id"], None)
        assert not any(e.get("kind") == "git.changes" for e in events)
    finally:
        runtime.close()

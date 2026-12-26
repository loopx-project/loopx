"""Tests for Slice 2a + 2b: Core managed turns and steering on OAR Antigravity (agy-cli)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any

import pytest

from loopx.agent_registry import load_goal_from_registry
from loopx.capabilities.native_chat.steward_managed_mode import (
    ManagedSessionTurn,
)
from loopx.chat.endpoint_catalog import oar_chat_endpoints
from loopx.chat.oar_chat_adapter import OarChatAdapter
from loopx.chat.agent import CodexChatAgentError
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.store import ChatSessionStore
from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
from loopx.hosts.oar_client import OarHostError

from test_native_steward_managed_mode import original, storage
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, configure_native_goal_check
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime

steward = steward_fixture


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    """Share one disposable SQLite-enabled Effect runtime across this module."""
    with managed_module_sqlite_runtime(tmp_path_factory, "managed-turn-oar-agy-runtime"):
        yield


class _FakeOarClient:
    """Deterministic in-process OAR client stub exercising OarChatAdapter end-to-end."""

    def __init__(
        self,
        *,
        responses: list[str] | None = None,
        steer_landed: str = "steered",
        steer_error: OarHostError | None = None,
        block_prompt_until: threading.Event | None = None,
        prompt_started: threading.Event | None = None,
        capabilities: dict[str, object] | None = None,
        stream_events: list[dict[str, object]] | None = None,
    ) -> None:
        self.responses = list(responses or ["Ready."])
        self.steer_landed = steer_landed
        self.steer_error = steer_error
        self.block_prompt_until = block_prompt_until
        self.prompt_started = prompt_started
        self.capabilities = capabilities
        self.stream_events = list(stream_events or [])
        self.opens: list[dict[str, object]] = []
        self.prompts: list[dict[str, object]] = []
        self.stream_limits: list[tuple[float | None, float | None]] = []
        self.steers: list[dict[str, object]] = []
        self.closed: list[str] = []
        self.live_sessions: set[str] = set()
        self._native_ids: dict[str, str] = {}
        self.selections: dict[str, dict[str, object]] = {}

    def open_session(self, params: dict[str, object], **_kwargs: object) -> dict[str, object]:
        self.opens.append(dict(params))
        key = f"oar-sess-{len(self.opens)}"
        native_id = str(params.get("resume") or f"native-agy-{len(self.opens)}")
        self.live_sessions.add(key)
        self._native_ids[key] = native_id
        self.selections[key] = {
            "model": params.get("model") or "gemini-4-argon",
            "effort": params.get("effort") or "high",
        }
        return {
            "session_key": key,
            "native_session_id": native_id,
            **(
                {"capabilities": dict(self.capabilities)}
                if self.capabilities is not None
                else {}
            ),
            **self.selections[key],
        }

    def prompt_stream(
        self,
        params: Any,
        *,
        on_event: Any,
        timeout: float | None,
        idle_timeout: float | None = None,
        launch_guard: Any = None,
    ) -> dict[str, object]:
        if launch_guard is not None:
            with launch_guard():
                resolved = params() if callable(params) else dict(params)
        else:
            resolved = params() if callable(params) else dict(params)
        self.stream_limits.append((timeout, idle_timeout))
        self.prompts.append(dict(resolved))
        session_key = str(resolved.get("sessionKey") or resolved.get("session_key") or "")
        native_id = self._native_ids.get(session_key, "native-agy-1")
        on_event({"kind": "turn_started", "sessionId": native_id, "agentPath": []})
        if self.prompt_started is not None:
            self.prompt_started.set()
        for extra in self.stream_events:
            on_event({**extra, "sessionId": extra.get("sessionId", native_id), "agentPath": extra.get("agentPath", [])})
        if self.block_prompt_until is not None:
            assert self.block_prompt_until.wait(timeout=10.0)
        text = self.responses.pop(0) if self.responses else "Done."
        on_event({"kind": "text_delta", "sessionId": native_id, "agentPath": [], "text": text})
        return {
            "kind": "ended",
            "outcome": {"kind": "completed"},
            "text": text,
            "native_session_id": native_id,
        }

    def steer_or_queue(
        self,
        session_key: str,
        text: str,
        *,
        input_id: str | None = None,
        expected_turn_id: str | None = None,
        require_steer: bool = False,
        images: list[dict[str, str]] | None = None,
    ) -> dict[str, object]:
        self.steers.append({
            "session_key": session_key,
            "input": text,
            "input_id": input_id,
            "expected_turn_id": expected_turn_id,
            "require_steer": require_steer,
            **({"images": [dict(img) for img in images]} if images is not None else {}),
        })
        if self.steer_error is not None:
            raise self.steer_error
        if self.steer_landed == "rejected":
            return {
                "schema_version": "loopx_oar_steer_result_v0",
                "session_key": session_key,
                "turn_id": expected_turn_id,
                "result": {"landed": "rejected", "code": "busy", "reason": "runtime refused input"},
            }
        return {
            "schema_version": "loopx_oar_steer_result_v0",
            "session_key": session_key,
            "turn_id": expected_turn_id,
            "result": {"landed": self.steer_landed},
        }

    def session_telemetry(self, session_key: str, **_kwargs: object) -> dict[str, object]:
        live = session_key in self.live_sessions
        return {
            "session_key": session_key,
            "status": {"kind": "idle" if live else "exited"},
            "exited": not live,
            **self.selections.get(session_key, {}),
        }

    def close_session(self, session_key: str, **_kwargs: object) -> None:
        self.live_sessions.discard(session_key)
        self.closed.append(session_key)


def _install_fake_cli(tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    binary = tmp_path / (f"{name}.exe" if sys.platform == "win32" else name)
    binary.touch(mode=0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    return binary


def test_managed_oar_requires_the_selected_model_and_effort_on_open_and_restore(
    steward, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_cli(tmp_path, "agy", monkeypatch)
    original_id, managed = original(steward)
    store, runtime, _, _, binding, *_ = steward
    plan = managed.prepare(binding["binding_id"], session_id=original_id)["plan"]
    actor = managed.prepare(
        binding["binding_id"], session_id=original_id, expected_plan_id=plan["plan_id"], execute=True,
    )["actor"]
    workspace = Path(load_goal_from_registry(runtime.registry_path, actor["goal_id"])["repo"])
    client = _FakeOarClient()
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: client)
    handshake = client.open_session
    selection = {"model": "gemini-4-carbon", "effort": "high"}
    observed = dict(selection)

    def open_session(params):
        return {**handshake(params), **observed}

    monkeypatch.setattr(client, "open_session", open_session)

    def create():
        return runtime.open_session(
            goal_id=actor["goal_id"], agent_id="agy-cli", work_dir=workspace,
            objective="Check the selected model", managed_agent_id=actor["agent_id"], mode="new",
            agent_model_id=selection["model"], agent_reasoning_effort=selection["effort"],
        )

    before = store.list_sessions(goal_id=actor["goal_id"])
    mismatches = ({"model": "gemini-4-neon"}, {"model": None}, {"effort": "low"}, {"effort": None})
    for mismatch in mismatches:
        observed = {**selection, **mismatch}
        with pytest.raises(CodexChatAgentError) as exc:
            create()
        assert exc.value.error_code == "unsupported_configuration"
        assert store.list_sessions(goal_id=actor["goal_id"]) == before
        assert not client.live_sessions and not client.prompts

    observed = dict(selection)
    session, resumed = create()
    assert not resumed
    sid = session["session_id"]
    original_thread = session["upstream_thread_id"]
    assert runtime.adapters[sid].idle_timeout_sec is runtime.adapters[sid].hard_timeout_sec is None
    runtime.idle_timeout_sec, runtime.hard_timeout_sec = 17.0, 31.0
    history = store.messages(sid)
    runtime.adapters.pop(sid).close_session()

    def restore():
        return runtime._ensure_adapter(store.load_session(sid), work_dir=workspace, objective="Resume")

    def unavailable(params):
        raise OarHostError("oar_model_confirmation_failed", "No selection", failure_kind="contract_rejected")

    with monkeypatch.context() as patch:
        patch.setattr(client, "open_session", unavailable)
        with pytest.raises(CodexChatAgentError, match="model or reasoning effort") as failure:
            restore()
        assert failure.value.error_code == "resume_failed"
        assert store.load_session(sid)["upstream_thread_id"] == original_thread
        assert not client.prompts and not client.live_sessions

    for mismatch in mismatches:
        observed = {**selection, **mismatch}
        with pytest.raises(CodexChatAgentError) as exc:
            restore()
        assert exc.value.error_code == "resume_failed"
        saved = store.load_session(sid)
        assert saved["status"] == "resume_failed" and saved["upstream_thread_id"] == original_thread
        assert saved["agent_model_id"] == saved["requested_agent_model_id"] == selection["model"]
        assert saved["agent_reasoning_effort"] == saved["requested_agent_reasoning_effort"] == selection["effort"]
        assert sid not in runtime.adapters and not client.live_sessions and not client.prompts
        assert store.messages(sid) == history

    # Idle ACP sessions can change their selection without changing thread or key.
    observed = dict(selection)
    for mismatch in mismatches:
        current = restore()
        assert (current.idle_timeout_sec, current.hard_timeout_sec) == (17.0, 31.0)
        assert restore() is current
        key, = client.live_sessions
        client.selections[key].update(mismatch)
        with monkeypatch.context() as patch:
            patch.setattr(client, "session_telemetry", lambda key, **_: {
                "session_key": key, "status": {"kind": "running"}, **client.selections[key],
            })
            assert current.healthcheck()  # A running handle still owns the active Turn.
        replacement = restore()
        assert replacement is not current and key in client.closed
        assert replacement.upstream_thread_id == original_thread
        assert len(client.live_sessions) == 1 and not client.prompts and store.messages(sid) == history
    key, = client.live_sessions
    client.selections[key]["model"] = "gemini-4-neon"
    observed = {**selection, "model": "gemini-4-neon"}
    with pytest.raises(CodexChatAgentError) as exc:
        restore()
    assert exc.value.error_code == "resume_failed"
    assert not client.live_sessions and not client.prompts and store.messages(sid) == history

    # Older sessions can retain a provider fallback alongside the user's pin.
    store.update_session(sid, agent_model_id="gemini-4-neon", agent_reasoning_effort="low")
    observed = dict(selection)
    adapter = restore()
    assert adapter.upstream_thread_id == original_thread and store.load_session(sid)["status"] == "ready"
    restored = store.load_session(sid)
    assert restored["agent_model_id"] == selection["model"] and restored["agent_reasoning_effort"] == selection["effort"]
    assert all(p["resume"] == original_thread for p in client.opens[len(mismatches) + 1:])
    assert all(p["model"] == selection["model"] and p["effort"] == selection["effort"] for p in client.opens)
    assert len(client.live_sessions) == 1 and not client.prompts and store.messages(sid) == history


@pytest.mark.parametrize(("provider", "case", "executor"), [
    ("file", "peer", "pi"), ("sqlite", "peer", "opencode"),
    ("file", "peer", "agy-cli"), ("sqlite", "peer", "agy-cli"), ("file", "non_git", "agy-cli"),
    ("sqlite", "mismatch", "agy-cli"), ("file", "mismatch", "agy-cli"), ("file", "lost_close", "agy-cli"),
    ("sqlite", "wrong_key", "agy-cli"), ("file", "changed", "agy-cli"), ("file", "ignored", "agy-cli"),
    ("sqlite", "partial", "agy-cli"), ("file", "locked", "agy-cli"), ("sqlite", "advanced", "agy-cli"),
    ("file", "hidden", "agy-cli"),
])
def test_first_native_thread_starts_in_the_admitted_peer_checkout(
    steward, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, case: str, executor: str,
) -> None:
    from loopx.capabilities.native_chat.managed_worktree import observed_worktree
    from loopx.chat.oar_observation import managed_oar_permission
    from tests.capabilities.test_managed_delivery_worktree import prepare_peer_repository
    from tests.capabilities.test_managed_launch_readback import native_post

    _install_fake_cli(tmp_path, "agy" if executor == "agy-cli" else executor, monkeypatch)
    original_id, managed = original(steward)
    store, runtime, _, _, binding, *_ = steward
    storage(runtime, provider)
    plan = managed.prepare(binding["binding_id"], session_id=original_id)["plan"]
    actor = managed.prepare(
        binding["binding_id"], session_id=original_id, expected_plan_id=plan["plan_id"], execute=True,
    )["actor"]
    goal_id, member = actor["goal_id"], actor["agent_id"]
    goal = load_goal_from_registry(runtime.registry_path, goal_id)
    workspace = Path(goal["repo"]).resolve()
    source = workspace / "managed-source.txt"
    source.write_text("ready")
    if case == "non_git":
        registry = json.loads(runtime.registry_path.read_text())
        entry = next(g for g in registry["goals"] if g["id"] == goal_id)
        entry["coordination"]["registered_agents"].append("peer")
        runtime.registry_path.write_text(json.dumps(registry))
    else:
        prepare_peer_repository(runtime, goal_id, source)
    cli(runtime, "todo", "add", "--goal-id", goal_id, "--role", "agent",
        "--claimed-by", member, "--priority", "P0", "--task-class", "advancement_task",
        "--action-kind", "validate", "--text", "Check the readiness signal.", "--execute")
    client = _FakeOarClient()
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: client)

    def create():
        return runtime.open_session(
            goal_id=goal_id, agent_id=executor, work_dir=workspace, objective="Check readiness",
            mode="new", managed_agent_id=member, agent_model_id="fixture-model",
            if_no_managed_session={"goal_instance_id": goal.get("goal_instance_id"), "subscription_slot": None},
        )

    if case not in {"peer", "non_git"}:
        from tests.capabilities.test_managed_delivery_worktree import git

        handshake, close = client.open_session, client.close_session
        monkeypatch.setattr(client, "open_session", lambda params: {**handshake(params), "model": "gemini-4-neon"})

        def finish_open(key, **kwargs):
            close(key, **kwargs)
            target = Path(client.opens[0]["cwd"])
            if case == "lost_close":
                raise OSError("lost acknowledgement")
            if case == "wrong_key":
                key = "other"
            if case == "partial":
                (store.sessions_root / target.parent.name.removeprefix("loopx-")).mkdir()
            if case == "ignored":
                exclude = workspace / ".git" / "info" / "exclude"
                exclude.write_text("keep.local\n")
                (target / "keep.local").write_text("private")
            if case == "locked":
                git(workspace, "worktree", "lock", str(target))
            if case in {"changed", "advanced", "hidden"}:
                if case == "hidden":
                    git(target, "update-index", "--assume-unchanged", source.name)
                (target / source.name).write_text("keep")
                if case == "advanced":
                    git(target, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgSign=false", "commit", "-am", "keep")
            return {"schema_version": "loopx_oar_session_closed_v0", "session_key": key, "closed": True}

        monkeypatch.setattr(client, "close_session", finish_open)
        before = store.list_sessions(goal_id=goal_id)
        with pytest.raises(CodexChatAgentError) as exc:
            create()
        assert exc.value.error_code == "unsupported_configuration"
        assert store.list_sessions(goal_id=goal_id) == before and not client.live_sessions and not client.prompts
        assert len(client.closed) == 1 and source.read_text() == "local edit"
        target = Path(client.opens[0]["cwd"])
        assert target != workspace
        entries = git(workspace, "worktree", "list", "--porcelain").splitlines()
        if case == "mismatch":
            assert not target.exists() and f"worktree {target}" not in entries
        else:
            assert target.is_dir() and f"worktree {target}" in entries
            if case == "ignored":
                assert (target / "keep.local").read_text() == "private"
            if case in {"changed", "advanced", "hidden"}:
                assert (target / source.name).read_text() == "keep"
        return

    session, resumed = create()
    assert session["agent_id"] == session["executor_endpoint_id"] == executor
    if case == "non_git":
        assert not resumed and not session.get("managed_worktree") and not client.prompts
        assert client.opens[0]["cwd"] == str(workspace) and not (workspace / ".git").exists()
        return
    sid = session["session_id"]
    assert not resumed and not session.get("continue_goal")
    assert session["managed_workspace_path"] == str(workspace)
    checkout = observed_worktree(store, session)
    assert checkout and checkout != workspace and (checkout / source.name).read_text() == "ready"
    assert source.read_text() == "local edit"
    opened, = client.opens
    assert opened["cwd"] == str(checkout) and not opened.get("resume")
    assert managed_oar_permission(runtime, session)["adapter_mode"] == "unrestricted_explicit"
    # A transient discovery error cannot prove that the member has no receiver.
    from loopx.chat import store as chat_store
    from loopx.chat.session_open import ManagedSessionConflict

    read = chat_store._read_json
    failures = []

    def fail_once(path):
        if path == store.sessions_root / sid / "session.json" and not failures:
            failures.append(path)
            raise OSError("unavailable receiver")
        return read(path)

    with monkeypatch.context() as fault:
        fault.setattr(chat_store, "_read_json", fail_once)
        with pytest.raises(ManagedSessionConflict):
            create()
    assert failures == [store.sessions_root / sid / "session.json"]
    scan = os.scandir
    failures.clear()

    def fail_scan_once(path):
        if str(path) == str(store.sessions_root) and not failures:
            failures.append(path)
            raise OSError("unavailable session directory")
        return scan(path)

    with monkeypatch.context() as fault:
        fault.setattr(os, "scandir", fail_scan_once)
        with pytest.raises(ManagedSessionConflict):
            create()
    assert len(failures) == 1
    with pytest.raises(ManagedSessionConflict):
        create()
    assert len(client.opens) == 1 and not client.prompts
    assert store.load_session(sid) == session
    post = native_post(runtime, sid, member)
    assert post(prepare_continuation=True)[0] == 200
    assert post(continue_goal=True, if_session_updated_at=session["updated_at"])[0] == 200
    assert post(continue_goal=False)[0] == 200
    assert len(client.opens) == 1 and not client.prompts
    runtime.adapters.pop(sid).close_session()
    current = store.load_session(sid)
    restored = runtime._ensure_adapter(current, work_dir=workspace, objective="Restore")
    assert restored.work_dir == checkout and client.opens[1]["cwd"] == str(checkout)
    assert client.opens[1]["resume"] == session["upstream_thread_id"]
    assert not client.prompts and not store.load_session(sid)["continue_goal"]


def test_agy_cli_stays_fail_closed_for_ordinary_chat_but_allows_explicit_managed_unrestricted_session(
    steward, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_cli(tmp_path, "agy", monkeypatch)
    _install_fake_cli(tmp_path, "kimi", monkeypatch)
    rows = {row["agent_id"]: row for row in oar_chat_endpoints(include_unavailable=True)}
    assert rows["agy-cli"]["available"] is False
    assert rows["agy-cli"]["unavailable_reason"] == "oar_read_only_unavailable"
    assert rows["agy-cli"]["executable_installed"] is True
    assert rows["agy-cli"]["managed_unrestricted_available"] is True
    assert rows["agy-cli"]["read_only_enforced"] is False
    assert rows["agy-cli"]["trust_scope"] == "unrestricted_native"
    assert rows["kimi"]["available"] is False
    assert rows["kimi"]["unavailable_reason"] == "oar_read_only_unavailable"
    assert rows["kimi"]["managed_unrestricted_available"] is False

    sid, managed = original(steward)
    binding = steward[4]
    plan = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(
        binding["binding_id"], session_id=sid, expected_plan_id=plan["plan_id"], execute=True,
    )["actor"]
    _, runtime, *_ = steward
    goal = load_goal_from_registry(runtime.registry_path, actor["goal_id"])
    workspace = Path(goal["repo"])

    # Ordinary (non-managed) chat on agy-cli remains fail-closed with oar_read_only_unavailable.
    with pytest.raises(CodexChatAgentError, match="oar_read_only_unavailable") as exc:
        runtime.open_session(
            goal_id=actor["goal_id"], agent_id="agy-cli", work_dir=workspace,
            objective="Ordinary read-only chat", mode="new",
        )
    assert exc.value.error_code == "agent_endpoint_unavailable"

    # Unsupported OAR runtime (kimi) stays rejected for managed sessions too.
    with pytest.raises(ValueError, match="supported (?:local )?Goal managed host"):
        runtime.open_session(
            goal_id=actor["goal_id"], agent_id="kimi", work_dir=workspace,
            objective="Managed session", mode="new", managed_agent_id=actor["agent_id"],
        )

    # Managed session on agy-cli opens with explicit unrestricted_explicit permission_mode.
    fake_client = _FakeOarClient()
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: fake_client)
    session, resumed = runtime.open_session(
        goal_id=actor["goal_id"], agent_id="agy-cli", work_dir=workspace,
        objective="Managed agy-cli session", channel_id=f"goal.{actor['goal_id']}",
        mode="new", managed_agent_id=actor["agent_id"],
    )
    assert not resumed
    assert session["agent_id"] == "agy-cli"
    assert session["executor_endpoint_id"] == "agy-cli"
    assert session["adapter_kind"] == "oar_runtime"
    assert fake_client.opens[0]["runtimeId"] == "antigravity"
    assert fake_client.opens[0]["permissionMode"] == "unrestricted_explicit"

    # The same session is still unrestricted on resume, but a detached
    # adapter cannot confirm the current permission mode.
    from types import SimpleNamespace
    from urllib.parse import urlencode

    from loopx.chat.server import ChatRequestHandler

    def permission():
        replies = []
        query = urlencode({"goal_id": actor["goal_id"], "managed_agent_id": actor["agent_id"],
                           "session_id": session["session_id"]})
        handler = SimpleNamespace(
            path="/api/chat/sessions?" + query,
            server=SimpleNamespace(registry_path=runtime.registry_path, runtime_controller=runtime,
                                   chat_store=runtime.store),
            _send_json=replies.append,
        )
        ChatRequestHandler._list_sessions(handler)
        row, = replies[0]["sessions"]
        assert row["session_id"] == session["session_id"]
        return row.get("managed_permission")

    confirmed = {"required_mode": "unrestricted_explicit", "adapter_mode": "unrestricted_explicit"}
    detached = {"required_mode": "unrestricted_explicit", "adapter_mode": None}
    assert permission() == confirmed
    # Re-opening / resuming the persisted managed session preserves unrestricted_explicit.
    runtime.adapters.pop(session["session_id"]).close_session()
    assert permission() == detached
    assert len(fake_client.opens) == 1 and not fake_client.prompts
    adapter = runtime._ensure_adapter(session, work_dir=workspace, objective="Resume managed agy-cli")
    assert isinstance(adapter, OarChatAdapter)
    assert adapter.permission_mode == "unrestricted_explicit"
    assert fake_client.opens[1]["permissionMode"] == "unrestricted_explicit"
    assert fake_client.opens[1]["resume"] == session["upstream_thread_id"]
    # An observed default is not a user selection to reapply on resume.
    assert session["agent_model_id"] and "model" not in fake_client.opens[1]
    key, = fake_client.live_sessions
    with monkeypatch.context() as patch:
        patch.setitem(fake_client.selections[key], "model", "new-provider-default")
        assert adapter.healthcheck()
    assert permission() == confirmed
    for field, value in (("runtime_id", "pi"), ("session_id", "different-thread"),
                         ("permission_mode", "read_only"), ("_unhealthy", True),
                         ("work_dir", tmp_path), ("resolved_model", "different-model"),
                         ("resolved_reasoning_effort", "low"), ("service_tier", "different-tier")):
        with monkeypatch.context() as patch:
            patch.setattr(adapter, field, value)
            assert permission() == detached, field
    assert len(fake_client.opens) == 2 and not fake_client.prompts

    # Publishing a private checkout must invalidate the original adapter's
    # confirmation even if the native thread and permission have not changed.
    from tests.capabilities.test_managed_delivery_worktree import git, prepare_peer_repository
    from tests.capabilities.test_managed_launch_readback import native_post

    source = workspace / "managed-source.txt"
    source.write_text("ready")
    prepare_peer_repository(runtime, actor["goal_id"], source)
    sid = session["session_id"]
    post = native_post(runtime, sid, actor["agent_id"])
    stamp = runtime.store.load_session(sid)["updated_at"]
    cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
        "--claimed-by", actor["agent_id"], "--priority", "P0", "--task-class", "advancement_task",
        "--action-kind", "validate", "--text", "Check the readiness signal.", "--execute")
    assert post(prepare_continuation=True)[0] == 200
    bound = runtime.store.load_session(sid)
    checkout = Path(bound["managed_worktree"])
    assert checkout != workspace and (checkout / source.name).read_text() == "ready"
    assert permission() == detached
    assert bound["updated_at"] == stamp
    # A delayed first wake or manual launch carries a still-valid timestamp.
    history = runtime.store.messages(sid)
    assert post(continue_goal=True, if_session_updated_at=stamp)[0] == 409
    assert post(operation_id="manual-first", if_session_updated_at=stamp)[0] == 409
    assert runtime.store.load_session(sid) == bound and runtime.store.messages(sid) == history
    assert runtime.store.turn_for_client(sid, "managed.manual-first") is None
    assert runtime.adapters[sid] is adapter and not fake_client.prompts and len(fake_client.opens) == 2
    # Only a transport that supports resuming in the new directory can confirm it.
    adapter = runtime._ensure_adapter(bound, work_dir=workspace, objective="Resume managed agy-cli")
    assert adapter.work_dir == checkout and permission() == confirmed
    bound = runtime.store.load_session(sid)
    git(checkout, "switch", "-c", "unrelated")
    assert permission() == detached
    assert runtime.store.load_session(sid) == bound
    adapter.close_session()
    assert permission() == detached
    assert len(fake_client.opens) == 3 and not fake_client.prompts


@pytest.mark.parametrize(
    ("agent_id", "executable", "runtime_id"),
    [("pi", "pi", "pi"), ("opencode", "opencode", "opencode")],
)
def test_pi_and_opencode_stay_fail_closed_for_ordinary_chat_but_admit_managed_unrestricted_sessions(
    steward, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent_id: str, executable: str, runtime_id: str,
) -> None:
    _install_fake_cli(tmp_path, executable, monkeypatch)
    rows = {row["agent_id"]: row for row in oar_chat_endpoints(include_unavailable=True)}
    assert rows[agent_id]["available"] is False
    assert rows[agent_id]["unavailable_reason"] == "oar_read_only_unavailable"
    assert rows[agent_id]["executable_installed"] is True
    assert rows[agent_id]["managed_unrestricted_available"] is True
    assert rows[agent_id]["read_only_enforced"] is False

    sid, managed = original(steward)
    binding = steward[4]
    plan = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(
        binding["binding_id"], session_id=sid, expected_plan_id=plan["plan_id"], execute=True,
    )["actor"]
    _, runtime, *_ = steward
    goal = load_goal_from_registry(runtime.registry_path, actor["goal_id"])
    workspace = Path(goal["repo"])

    # Ordinary read-only chat remains fail-closed.
    with pytest.raises(CodexChatAgentError, match="oar_read_only_unavailable") as exc:
        runtime.open_session(
            goal_id=actor["goal_id"], agent_id=agent_id, work_dir=workspace,
            objective=f"Ordinary read-only {agent_id} chat", mode="new",
        )
    assert exc.value.error_code == "agent_endpoint_unavailable"

    fake_client = _FakeOarClient(responses=['{"result_kind": "wait", "summary": "Observed."}'])
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: fake_client)
    session, resumed = runtime.open_session(
        goal_id=actor["goal_id"], agent_id=agent_id, work_dir=workspace,
        objective=f"Managed {agent_id} session", channel_id=f"goal.{actor['goal_id']}",
        mode="new", managed_agent_id=actor["agent_id"],
    )
    assert not resumed
    assert session["agent_id"] == agent_id
    assert session["executor_endpoint_id"] == agent_id
    assert session["adapter_kind"] == "oar_runtime"
    assert fake_client.opens[0]["runtimeId"] == runtime_id
    assert fake_client.opens[0]["permissionMode"] == "unrestricted_explicit"

    # Native Task turn disclosure validates the exact runtime_id and rejects mismatched runtimes.
    adapter = runtime.adapters[session["session_id"]]
    assert isinstance(adapter, OarChatAdapter)

    @contextmanager
    def _guard():
        yield

    adapter._launch_guard = _guard
    valid_policy = {
        "type": "unrestricted_explicit",
        "permissionMode": "unrestricted_explicit",
        "oarRuntimeId": runtime_id,
        "sandboxEnforced": False,
        "readOnlyEnforced": False,
        "workspacePath": str(workspace.resolve()),
        "admittedWriteScope": "workspace_write",
    }
    with pytest.raises(ValueError, match="does not match"):
        adapter.start_native_task_turn("Run task.", None, {**valid_policy, "oarRuntimeId": "antigravity"})
    result = adapter.start_native_task_turn("Run task.", None, valid_policy)
    assert result["message"] == '{"result_kind": "wait", "summary": "Observed."}'
    assert fake_client.prompts[-1]["input"] == "Run task."


@pytest.mark.parametrize(("override", "configured", "expected"), [
    (None, None, None), ("invalid", None, None), ("nan", None, None), ("inf", None, None),
    ("0", None, None), ("180", None, 180.0), ("180", 90.0, 90.0),
])
def test_oar_chat_adapter_native_task_turn_enforces_guard_and_honest_unrestricted_disclosure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override, configured, expected,
) -> None:
    if override is None:
        monkeypatch.delenv("LOOPX_MANAGED_OAR_IDLE_TIMEOUT_SECONDS", raising=False)
    else:
        monkeypatch.setenv("LOOPX_MANAGED_OAR_IDLE_TIMEOUT_SECONDS", override)
    client = _FakeOarClient(responses=['{"result_kind": "wait", "summary": "Observed."}'])
    adapter = OarChatAdapter.start(
        runtime_id="antigravity",
        display_name="Antigravity CLI",
        work_dir=tmp_path,
        model="gemini-4-carbon",
        reasoning_effort="high",
        permission_mode="unrestricted_explicit",
        oar_client=client, idle_timeout_sec=configured,
    )
    valid_policy = {
        "type": "unrestricted_explicit",
        "permissionMode": "unrestricted_explicit",
        "oarRuntimeId": "antigravity",
        "sandboxEnforced": False,
        "readOnlyEnforced": False,
        "workspacePath": str(tmp_path.resolve()),
        "admittedWriteScope": "workspace_write",
    }
    try:
        # Missing launch guard fails closed before dispatch.
        with pytest.raises(ValueError, match="launch guard"):
            adapter.start_native_task_turn("Run task.", None, valid_policy)
        assert client.prompts == []

        guard_events: list[str] = []

        @contextmanager
        def tracking_guard():
            guard_events.append("enter")
            yield
            guard_events.append("exit")

        adapter._launch_guard = tracking_guard

        # Never falsely accept Codex readOnly/workspaceWrite sandbox claims.
        for bad_policy in (
            {"type": "readOnly", "networkAccess": False},
            {"type": "workspaceWrite", "writableRoots": [str(tmp_path.resolve())], "networkAccess": False},
            {**valid_policy, "sandboxEnforced": True},
            {**valid_policy, "readOnlyEnforced": True},
            {**valid_policy, "workspacePath": str((tmp_path / "other").resolve())},
            {**valid_policy, "oarRuntimeId": "kimi"},
        ):
            with pytest.raises(ValueError):
                adapter.start_native_task_turn("Run task.", None, bad_policy)
        assert client.prompts == []

        # A launch guard refusal blocks prompt dispatch completely.
        @contextmanager
        def rejecting_guard():
            raise FirstPartyHostRuntimeRejected("stale_goal_authority")
            yield  # pragma: no cover

        adapter._launch_guard = rejecting_guard
        with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_authority"):
            adapter.start_native_task_turn("Run task.", None, valid_policy)
        assert client.prompts == []

        # Valid launch guard + honest unrestricted_explicit policy dispatches raw prompt and discloses policy.
        adapter._launch_guard = tracking_guard
        events: list[tuple[str, dict[str, Any]]] = []
        reply = adapter.start_native_task_turn(
            "RAW_NATIVE_PROMPT",
            lambda kind, payload: events.append((kind, payload)),
            valid_policy,
        )
        assert client.stream_limits == [(None, expected)]
        assert guard_events == ["enter", "exit"]
        assert len(client.prompts) == 1
        assert client.prompts[0]["input"] == "RAW_NATIVE_PROMPT"
        assert client.prompts[0]["expectedModel"] == "gemini-4-carbon"
        assert client.prompts[0]["expectedEffort"] == "high"
        assert reply["message"] == '{"result_kind": "wait", "summary": "Observed."}'
        started = next(payload for kind, payload in events if kind == "turn.started")
        assert started["sandbox_policy"]["type"] == "unrestricted_explicit"
        assert started["sandbox_policy"]["sandboxEnforced"] is False
        assert started["sandbox_policy"]["readOnlyEnforced"] is False

        # Read-only OarChatAdapter refuses start_native_task_turn even with a launch guard.
        ro_adapter = OarChatAdapter.start(
            runtime_id="antigravity",
            display_name="Antigravity CLI",
            work_dir=tmp_path,
            permission_mode="read_only",
            oar_client=client,
        )
        ro_adapter._launch_guard = tracking_guard
        with pytest.raises(ValueError, match="unrestricted_explicit"):
            ro_adapter.start_native_task_turn("Run task.", None, valid_policy)
        ro_adapter.close_session()
    finally:
        adapter.close_session()


@pytest.mark.parametrize(
    ("landed", "expected_mode"),
    [("steered", "mid_turn_steer"), ("queued", "queued_next_turn")],
)
def test_oar_chat_adapter_and_runtime_steer_active_turn_surfaces_steered_vs_queued(
    tmp_path: Path, landed: str, expected_mode: str,
) -> None:
    prompt_started = threading.Event()
    release_prompt = threading.Event()
    client = _FakeOarClient(
        responses=["Completed after steering."],
        steer_landed=landed,
        block_prompt_until=release_prompt,
        prompt_started=prompt_started,
    )
    store = ChatSessionStore(tmp_path / "chat")
    with closing(ChatRuntimeController(store=store, codex_bin="missing-codex")) as controller:
        adapter = OarChatAdapter.start(
            runtime_id="antigravity",
            display_name="Antigravity CLI",
            work_dir=tmp_path,
            permission_mode="unrestricted_explicit",
            oar_client=client,
        )
        session = store.create_session(
            goal_id="goal-oar-steer",
            agent_id="agy-cli",
            executor_endpoint_id="agy-cli",
            adapter_kind="oar_runtime",
            upstream_thread_id=adapter.upstream_thread_id,
            channel_id="goal.goal-oar-steer",
        )
        controller.adapters[session["session_id"]] = adapter

        turn, created = controller.submit_turn(
            session_id=session["session_id"],
            client_turn_id="initial-turn",
            message="Start work.",
            work_dir=tmp_path,
            objective="Test live steering",
        )
        assert created
        assert prompt_started.wait(timeout=5.0)
        # Wait briefly for turn.started to persist upstream_turn_id.
        deadline = time.monotonic() + 5.0
        upstream_id = ""
        while time.monotonic() < deadline:
            loaded = store.load_turn(session["session_id"], turn["turn_id"]) or {}
            upstream_id = str(loaded.get("upstream_turn_id") or "")
            if upstream_id:
                break
            time.sleep(0.02)
        assert upstream_id

        # Wrong expected_turn_id fails closed on adapter directly.
        with pytest.raises(CodexChatAgentError) as mismatch:
            adapter.steer_turn("Wrong turn", "turn-does-not-exist", "msg-mismatch")
        assert mismatch.value.error_code == "steer_turn_mismatch"

        steered_turn, delivered = controller.steer_active_turn(
            session_id=session["session_id"],
            client_ingress_id=f"ingress-{landed}",
            message="Focus on tests next.",
            expected_turn_id=turn["turn_id"],
            origin="lark",
        )
        assert delivered is True
        assert steered_turn["turn_id"] == turn["turn_id"]
        assert len(client.steers) == 1
        assert client.steers[0]["expected_turn_id"] == upstream_id
        assert client.steers[0]["require_steer"] is False

        receipt = store.steering_receipt(session["session_id"], f"ingress-{landed}")
        assert receipt is not None
        assert receipt["status"] == "delivered"
        assert receipt["native_steering"]["landed"] == landed
        assert receipt["native_steering"]["delivery_mode"] == expected_mode

        events = store.events_after(session["session_id"], turn["turn_id"], None)
        steered_events = [row for row in events if row.get("kind") == "turn.steered"]
        assert len(steered_events) == 1
        assert steered_events[0]["payload"]["landed"] == landed
        assert steered_events[0]["payload"]["delivery_mode"] == expected_mode

        release_prompt.set()
        completed = controller.wait_for_turn(session_id=session["session_id"], turn_id=turn["turn_id"])
        assert completed["status"] == "completed"


@pytest.mark.parametrize("accept", [True, False])
def test_early_steering_waits_for_the_same_root_prompt(tmp_path: Path, accept: bool) -> None:
    """A local turn ID is interruptible before the daemon has a prompt to steer."""
    waiting, proceed, finish_prompt = threading.Event(), threading.Event(), threading.Event()

    class ConnectingClient(_FakeOarClient):
        def prompt_stream(self, params: Any, *, on_event: Any, timeout: float | None = None) -> dict[str, object]:
            resolved = params()
            root = self._native_ids[resolved["sessionKey"]]
            on_event({"kind": "turn_started", "sessionId": root, "agentPath": ["child"]})
            on_event({"kind": "turn_started", "sessionId": "other", "agentPath": []})
            waiting.set()
            assert proceed.wait(5)
            if not accept:
                raise FirstPartyHostRuntimeRejected("stale_goal_authority")
            return super().prompt_stream(resolved, on_event=on_event, timeout=timeout)

    client = ConnectingClient(responses=["Original finished."], block_prompt_until=finish_prompt)
    adapter = OarChatAdapter.start(
        runtime_id="antigravity", display_name="Antigravity CLI", work_dir=tmp_path,
        permission_mode="unrestricted_explicit", oar_client=client,
    )
    started: list[str] = []

    def observe(kind: str, payload: dict[str, Any]) -> None:
        if kind == "turn.started":
            started.append(payload["upstream_turn_id"])

    with ExitStack() as scope, ThreadPoolExecutor(max_workers=2) as workers:
        scope.callback(adapter.close_session)
        task = workers.submit(adapter.start_turn, "Start.", observe)
        try:
            assert waiting.wait(5)
            target, = started
            steering = workers.submit(adapter.steer_turn, "Adjust.", target, "early")
            with pytest.raises(TimeoutError):
                steering.result(timeout=0.1)
            assert not client.steers
            proceed.set()
            if accept:
                assert steering.result(timeout=5)["landed"] == "steered"
                assert [call["expected_turn_id"] for call in client.steers] == [target]
            else:
                with pytest.raises(CodexChatAgentError):
                    steering.result(timeout=5)
                assert not client.steers
        finally:
            proceed.set()
            finish_prompt.set()
        if accept:
            assert task.result(timeout=5)["message"] == "Original finished."
        else:
            with pytest.raises(FirstPartyHostRuntimeRejected):
                task.result(timeout=5)


def test_oar_chat_adapter_steer_turn_surfaces_rejection_fail_closed(tmp_path: Path) -> None:
    prompt_started = threading.Event()
    release_prompt = threading.Event()
    client = _FakeOarClient(
        responses=["Done."],
        steer_landed="rejected",
        block_prompt_until=release_prompt,
        prompt_started=prompt_started,
    )
    adapter = OarChatAdapter.start(
        runtime_id="antigravity",
        display_name="Antigravity CLI",
        work_dir=tmp_path,
        permission_mode="unrestricted_explicit",
        oar_client=client,
    )
    turn_id_holder: list[str] = []

    def _run() -> None:
        adapter.start_turn(
            "Run.",
            lambda kind, payload: turn_id_holder.append(str(payload["upstream_turn_id"]))
            if kind == "turn.started"
            else None,
        )

    worker = threading.Thread(target=_run)
    worker.start()
    try:
        assert prompt_started.wait(timeout=5.0)
        assert turn_id_holder
        with pytest.raises(CodexChatAgentError) as exc:
            adapter.steer_turn("Adjust.", turn_id_holder[0], "msg-rej")
        assert exc.value.error_code == "steer_rejected"
    finally:
        release_prompt.set()
        worker.join(timeout=5.0)
        adapter.close_session()


def test_managed_images_require_a_local_member_and_a_capable_live_session(tmp_path: Path) -> None:
    from loopx.capabilities.native_chat.codex_adapter import start_attachment_turn
    from loopx.chat.attachments import local_image_capabilities, normalize_local_chat_attachments

    session = dict(session_mode="managed_runtime", managed_agent_id="reader", agent_id="agy-cli",
                   adapter_kind="oar_runtime", executor_endpoint_id="agy-cli")
    from types import SimpleNamespace
    controller = SimpleNamespace(lock=threading.RLock(), adapters={})
    assert local_image_capabilities(session, controller) == {"input_images": True}
    images = [{"name": "map.png", "data_url": "data:image/png;base64,AQID"}]
    for change in ({"managed_agent_id": ""}, {"executor_endpoint_id": "pi"}, {"steward_context": {}},
                   {"project_context": {"audience": "group"}}, {"session_mode": "attached"}):
        other = {**session, **change}
        assert not local_image_capabilities(other, controller)
        with pytest.raises(ValueError):
            normalize_local_chat_attachments(other, images, local_controller=controller)
    with pytest.raises(ValueError):
        normalize_local_chat_attachments(session, images, local_controller=None)
    with pytest.raises(ValueError):
        normalize_local_chat_attachments(session, [{"data_url": "data:text/plain;base64,AQID"}], local_controller=controller)

    client = _FakeOarClient()
    adapter = OarChatAdapter("antigravity", "Example", tmp_path, "", oar_client=client,
                             permission_mode="unrestricted_explicit")
    def submit(origin, actor):
        start_attachment_turn(adapter, actor, {"origin": origin}, "Do not send the caption alone.",
                              lambda *_: None, images)
    with pytest.raises(ValueError, match="does not match"):
        submit("external", session)
    with pytest.raises(ValueError, match="does not match"):
        submit("web", {**session, "agent_id": "pi", "executor_endpoint_id": "pi"})
    assert not client.opens
    with pytest.raises(ValueError, match="did not advertise"):
        submit("web", session)
    assert len(client.opens) == 1 and not client.prompts
    adapter.close_session()


@pytest.mark.parametrize("declared,echo", [(True, False), (False, False), pytest.param(True, True, id="echo")])
@pytest.mark.parametrize("provider,endpoint,runtime_id", [
    ("file", "agy-cli", "antigravity"), ("sqlite", "agy-cli", "antigravity"),
    ("sqlite", "pi", "pi"), ("sqlite", "opencode", "opencode"),
])
def test_managed_session_turn_executes_and_commits_on_oar(
    steward, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, endpoint: str, runtime_id: str,
    declared: bool, echo: bool,
) -> None:
    from loopx.configure_goal import configure_goal
    from loopx.cli_commands import turn as turn_command

    _install_fake_cli(tmp_path, "agy" if endpoint == "agy-cli" else endpoint, monkeypatch)
    sid, managed = original(steward)
    storage(steward[1], provider)
    binding = steward[4]
    plan = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(
        binding["binding_id"], session_id=sid, expected_plan_id=plan["plan_id"], execute=True,
    )["actor"]
    store, runtime, *_ = steward
    goal = load_goal_from_registry(runtime.registry_path, actor["goal_id"])
    workspace = Path(goal["repo"])

    candidate = {
        "result_kind": "validated_completion",
        "classification": "implementation",
        "summary": "Verified readiness source via OAR Antigravity.",
        "next_action": "Continue authorized Goal work.",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "The original task remains current.",
        "work_evidence": ["managed-source.txt contains ready"],
        "validation_evidence": ["Independent validator checked managed-source.txt"],
    }
    if not declared:
        candidate.pop("validation_evidence")
    observation_result = {
        "result_kind": "wait", "classification": "observation",
        "summary": "Observed the source.", "next_action": "Validate it.",
    }
    class ImageClient(_FakeOarClient):
        def open_session(self, params, **kwargs):
            return {**super().open_session(params, **kwargs), "capabilities": {"images": True}}

        def prompt_stream(self, params, *, on_event, timeout=None, launch_guard=None):
            result = super().prompt_stream(params, on_event=on_event, timeout=timeout, launch_guard=launch_guard)
            if len(self.prompts) == 1:
                image, = self.prompts[0]["images"]
                source = Path(image["path"])
                assert image["mediaType"] == "image/png"
                assert source.read_bytes() == b"image fixture"
                assert source.stat().st_mode & 0o777 == 0o600
                assert "Confirm workspace readiness." in self.prompts[0]["input"]
                assert "base64" not in self.prompts[0]["input"]
            else:
                assert "images" not in self.prompts[-1]
            return result

    fake_client = ImageClient(responses=[
        "Initial chat ok.", json.dumps(observation_result), json.dumps(candidate), json.dumps(observation_result),
    ])
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: fake_client)

    session, _ = runtime.open_session(
        goal_id=actor["goal_id"],
        agent_id=endpoint,
        work_dir=workspace,
        objective="Execute Goal work via OAR Antigravity",
        channel_id=f"goal.{actor['goal_id']}",
        mode="new",
        managed_agent_id=actor["agent_id"],
    )
    assert session["agent_id"] == endpoint
    assert session["adapter_kind"] == "oar_runtime"

    # Exercise the same history and submission routes as the Workbench composer.
    from http.client import HTTPConnection
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

    with ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler) as server:
        server.chat_store, server.runtime_controller = store, runtime
        server.registry_path, server.verbose = runtime.registry_path, False
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()

        def request(body=None, *, expected=None):
            with closing(HTTPConnection(*server.server_address, timeout=15)) as connection:
                route = f"/api/chat/sessions/{session['session_id']}"
                if body is None:
                    connection.request("GET", route)
                else:
                    connection.request("POST", route + "/turns", json.dumps(body), {"Content-Type": "application/json"})
                response = connection.getresponse()
                assert response.status == (expected or (200 if body is None else 202)), response.read()
                return json.loads(response.read())

        try:
            advertised = request()["session"]
            assert advertised["input_images"] is True and not advertised.get("steering_images")
            image = {"name": "map.png", "data_url": "data:image/png;base64,aW1hZ2UgZml4dHVyZQ=="}
            # A parked session may be resumed against a host with different capabilities.
            with monkeypatch.context() as ctx:
                limited = _FakeOarClient()
                opened = limited.open_session
                ctx.setattr(limited, "open_session", lambda p: {**opened(p), "capabilities": {"images": False}})
                adapter = OarChatAdapter(runtime_id, "Example", workspace, "", oar_client=limited,
                                         permission_mode="unrestricted_explicit")
                adapter._ensure_oar_session()
                ctx.setitem(runtime.adapters, session["session_id"], adapter)
                try:
                    assert not request()["session"].get("input_images")
                    rejected = request({"message": "Unsent", "attachments": [image]}, expected=400)
                    assert rejected["delivery_state"] == "not_delivered" and rejected["turn_replay_safe"]
                    assert not limited.prompts and not any(row.get("attachments") for row in request()["messages"])
                finally:
                    adapter.close_session()
            initial_turn = request({"message": "Confirm workspace readiness.",
                                    "client_turn_id": "initial-agy-question", "attachments": [image]})
            assert finish(runtime, initial_turn)["status"] == "completed"
            messages = request()["messages"]
            assert [a["data_url"] for row in messages if row["role"] == "user"
                    for a in row["attachments"]] == [image["data_url"]]
        finally:
            server.shutdown()
            worker.join()
            del server.runtime_controller  # The steward fixture owns the runtime.
    assert not Path(fake_client.prompts[0]["images"][0]["path"]).exists()

    observation = workspace / "managed-source.txt"
    observation.write_text("ready")
    declaration = [
        sys.executable, "-c",
        "from pathlib import Path; assert Path('managed-source.txt').read_text() == 'ready'",
    ]
    added = cli(
        runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
        "--text", "Validate readiness source on OAR agy-cli.", "--claimed-by", actor["agent_id"],
        "--action-kind", "validate", "--continuation-policy", "same_agent_non_delivery",
        *(["--validation-command-json", json.dumps(declaration)] if declared else []), "--execute",
    )
    todo_id = added["todo_id"]
    if declared:
        configure_native_goal_check(runtime, actor, todo_id, observation)

    service = ManagedSessionTurn(runtime)
    req = service._request(session["session_id"], actor["agent_id"], "oar-op-1", todo_id)
    assert req["host"] == "oar"

    # Drop in-memory adapter to also prove resume path restores unrestricted_explicit cleanly.
    runtime.adapters.pop(session["session_id"]).close_session()
    prompt_count_before = len(fake_client.prompts)

    observed, created = service.submit(
        session["session_id"], agent_id=actor["agent_id"], operation_id="oar-observe", todo_id=todo_id,
    )
    assert created
    assert finish(runtime, observed)["response"]["native_loopx"]["effects"]["host_invoked"]

    if echo:
        # A background tool finishes after the first answer. The host
        # repeats the entire answer within the same root text stream.
        answer = json.dumps(candidate)
        fake_client.stream_events = [{"kind": "text_delta", "text": part} for part in (answer[:12], answer[12:])]
    accepted, created = service.submit(
        session["session_id"],
        agent_id=actor["agent_id"],
        operation_id="oar-op-1",
        todo_id=todo_id,
    )
    assert created
    completed = finish(runtime, accepted)
    fake_client.stream_events = []
    result = completed["response"]["native_loopx"]
    assert result["quota_slot_spend_count"] == 1
    assert result["status"] == "committed", json.dumps(result)
    assert result["effects"]["host_invoked"] is True
    assert result["effects"]["quota_spent"] is True
    assert result["validation"]["status"] == "passed"
    if not declared:
        assert result["validation"]["validator_kind"] == "todo_lifecycle"
    assert len(fake_client.prompts) == prompt_count_before + 2

    cold, warm = [str(row["input"]) for row in fake_client.prompts[-2:]]
    assert "Turn request:" in cold and '"context_read":' in cold
    assert "omit path_delta_mode and agent_vision_json" in cold
    assert "omit progress_observation_json" in cold
    assert "one JSON object with result_kind" in warm and "--select /instructions" in warm
    assert '"continuity_basis":"captured_file"' in warm
    assert len(warm.encode()) < len(cold.encode())

    # Verify honest sandbox_policy disclosure on turn.started event.
    events = store.events_after(session["session_id"], accepted["turn_id"], None)
    started_events = [row for row in events if row.get("kind") == "turn.started"]
    assert started_events
    disclosed = started_events[-1]["payload"]["sandbox_policy"]
    assert disclosed["type"] == "unrestricted_explicit"
    assert disclosed["oarRuntimeId"] == runtime_id
    assert disclosed["sandboxEnforced"] is False
    assert disclosed["readOnlyEnforced"] is False

    # Verify Todo is durably completed and replay is idempotent without re-invoking OAR.
    todo = cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", todo_id)["todo"]
    assert todo["status"] == "done" and todo["done"] is True
    _, replay_created = service.submit(
        session["session_id"],
        agent_id=actor["agent_id"],
        operation_id="oar-op-1",
        todo_id=todo_id,
    )
    assert replay_created is False
    assert len(fake_client.prompts) == prompt_count_before + 2

    # The next admission is governance-only and must retain the same OAR runtime.
    assert configure_goal(registry_path=runtime.registry_path, goal_id=actor["goal_id"],
                          execution_replan_after_turns=1, execute=True)["ok"]
    cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
        "--text", "Check another source.", "--action-kind", "validate", "--claimed-by", actor["agent_id"], "--execute")
    handle = turn_command.handle_turn_command
    routes = []
    def record_route(args, **kwargs):
        routes.append((args.host, args.oar_runtime))
        return handle(args, **kwargs)
    monkeypatch.setattr(turn_command, "handle_turn_command", record_route)
    review, _ = service.submit(session["session_id"], agent_id=actor["agent_id"], operation_id="oar-review")
    done = finish(runtime, review)
    assert done["status"] == "completed", done.get("error")
    assert done["response"]["native_loopx"]["result_kind"] == "wait"
    assert "Steward governance replan context" in fake_client.prompts[-1]["input"]
    assert routes == [("oar", runtime_id)]


@pytest.mark.parametrize(
    ("steer_landed", "expected_mode"),
    [("steered", "mid_turn_steer"), ("queued", "queued_next_turn")],
)
def test_oar_steering_retry_recovers_interrupted_local_write_without_resend(
    steward,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    steer_landed: str,
    expected_mode: str,
) -> None:
    _install_fake_cli(tmp_path, "agy", monkeypatch)
    sid, managed = original(steward)
    binding = steward[4]
    plan = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(
        binding["binding_id"], session_id=sid, expected_plan_id=plan["plan_id"], execute=True,
    )["actor"]
    store, runtime, *_ = steward
    goal = load_goal_from_registry(runtime.registry_path, actor["goal_id"])
    workspace = Path(goal["repo"])

    prompt_started = threading.Event()
    release_prompt = threading.Event()
    fake_client = _FakeOarClient(
        responses=["Completed after steering."],
        steer_landed=steer_landed,
        prompt_started=prompt_started,
        block_prompt_until=release_prompt,
    )
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: fake_client)

    session, _ = runtime.open_session(
        goal_id=actor["goal_id"],
        agent_id="agy-cli",
        work_dir=workspace,
        objective="Execute Goal work via OAR Antigravity",
        channel_id=f"goal.{actor['goal_id']}",
        mode="new",
        managed_agent_id=actor["agent_id"],
    )
    active_turn, _ = runtime.submit_turn(
        session_id=session["session_id"],
        client_turn_id=f"running-turn-{steer_landed}",
        message="Start long task.",
        work_dir=workspace,
        objective="Execute Goal work via OAR Antigravity",
    )
    try:
        assert prompt_started.wait(timeout=5.0)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            loaded_turn = store.load_turn(session["session_id"], active_turn["turn_id"])
            if loaded_turn and loaded_turn.get("upstream_turn_id"):
                break
            time.sleep(0.02)
        else:
            pytest.fail("timed out waiting for active OAR turn upstream_turn_id")

        real_append_message = store.append_message
        interrupted = {"raised": False}

        def fail_once_on_steer_message(*args: Any, **kwargs: Any) -> Any:
            if (
                not interrupted["raised"]
                and isinstance(kwargs.get("message_id"), str)
                and kwargs["message_id"].startswith("steer-")
            ):
                interrupted["raised"] = True
                raise OSError("simulated local message write interruption")
            return real_append_message(*args, **kwargs)

        monkeypatch.setattr(store, "append_message", fail_once_on_steer_message)
        ingress_id = f"ingress-oar-{steer_landed}"

        # First attempt delivers upstream once, persists OAR landing, then hits
        # a transient local write interruption before completing the local message.
        with pytest.raises(OSError, match="simulated local message write interruption"):
            runtime.steer_active_turn(
                session_id=session["session_id"],
                client_ingress_id=ingress_id,
                message="Please prioritize test coverage.",
                expected_turn_id=active_turn["turn_id"],
                origin="lark",
            )
        assert len(fake_client.steers) == 1
        pending = store.steering_receipt(session["session_id"], ingress_id)
        assert pending is not None
        assert pending["status"] == "pending"
        assert pending["native_steering"]["adapter_kind"] == "oar_runtime"
        assert pending["native_steering"]["landed"] == steer_landed
        assert pending["native_steering"]["delivery_mode"] == expected_mode

        # Retrying with the exact same ingress_id recovers local message,
        # turn.steered event (preserving landed/delivery_mode), and delivered
        # receipt WITHOUT issuing a second upstream OAR send.
        recovered_turn, created = runtime.steer_active_turn(
            session_id=session["session_id"],
            client_ingress_id=ingress_id,
            message="Please prioritize test coverage.",
            expected_turn_id=active_turn["turn_id"],
            origin="lark",
        )
        assert created is False
        assert recovered_turn["turn_id"] == active_turn["turn_id"]
        assert len(fake_client.steers) == 1

        settled = store.steering_receipt(session["session_id"], ingress_id)
        assert settled is not None
        assert settled["status"] == "delivered"
        assert settled["active_turn_id"] == active_turn["turn_id"]
        assert settled["error_code"] is None

        steered_messages = [
            msg
            for msg in store.messages(session["session_id"])
            if str(msg.get("message_id") or "").startswith("steer-")
        ]
        assert len(steered_messages) == 1
        assert steered_messages[0]["text"] == "Please prioritize test coverage."

        steered_events = [
            event
            for event in store.events_after(session["session_id"], active_turn["turn_id"], None)
            if event.get("kind") == "turn.steered"
        ]
        assert len(steered_events) == 1
        assert steered_events[0]["payload"]["client_ingress_id"] == ingress_id
        assert steered_events[0]["payload"]["origin"] == "lark"
        assert steered_events[0]["payload"]["landed"] == steer_landed
        assert steered_events[0]["payload"]["delivery_mode"] == expected_mode

        # A subsequent replay remains idempotent with no duplicate writes or sends.
        replayed_turn, replayed_created = runtime.steer_active_turn(
            session_id=session["session_id"],
            client_ingress_id=ingress_id,
            message="Please prioritize test coverage.",
            expected_turn_id=active_turn["turn_id"],
            origin="lark",
        )
        assert replayed_created is False
        assert replayed_turn["turn_id"] == active_turn["turn_id"]
        assert len(fake_client.steers) == 1
        assert len(
            [
                event
                for event in store.events_after(session["session_id"], active_turn["turn_id"], None)
                if event.get("kind") == "turn.steered"
            ]
        ) == 1
    finally:
        release_prompt.set()
        finish(runtime, active_turn)


def test_oar_steering_retry_refuses_missing_or_mismatched_receipt_without_resend(
    steward, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.capabilities.native_chat.queued_admission import _steering_client_message_id

    _install_fake_cli(tmp_path, "agy", monkeypatch)
    sid, managed = original(steward)
    binding = steward[4]
    plan = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(
        binding["binding_id"], session_id=sid, expected_plan_id=plan["plan_id"], execute=True,
    )["actor"]
    store, runtime, *_ = steward
    goal = load_goal_from_registry(runtime.registry_path, actor["goal_id"])
    workspace = Path(goal["repo"])

    prompt_started = threading.Event()
    release_prompt = threading.Event()
    fake_client = _FakeOarClient(
        responses=["Done."],
        prompt_started=prompt_started,
        block_prompt_until=release_prompt,
    )
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: fake_client)

    session, _ = runtime.open_session(
        goal_id=actor["goal_id"],
        agent_id="agy-cli",
        work_dir=workspace,
        objective="Execute Goal work via OAR Antigravity",
        channel_id=f"goal.{actor['goal_id']}",
        mode="new",
        managed_agent_id=actor["agent_id"],
    )
    active_turn, _ = runtime.submit_turn(
        session_id=session["session_id"],
        client_turn_id="running-turn-neg",
        message="Start task.",
        work_dir=workspace,
        objective="Execute Goal work via OAR Antigravity",
    )
    try:
        assert prompt_started.wait(timeout=5.0)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            loaded_turn = store.load_turn(session["session_id"], active_turn["turn_id"])
            if loaded_turn and loaded_turn.get("upstream_turn_id"):
                break
            time.sleep(0.02)
        else:
            pytest.fail("timed out waiting for active OAR turn upstream_turn_id")
        upstream_turn_id = str(loaded_turn["upstream_turn_id"])
        thread_id = str(store.load_session(session["session_id"])["upstream_thread_id"])

        # Case 1: Pending receipt saved before upstream OAR acknowledgement (no landed/delivery_mode).
        unconfirmed_id = "ingress-oar-unconfirmed"
        store.create_ingress_receipt(
            session["session_id"],
            client_ingress_id=unconfirmed_id,
            mode="live_steering",
            message="Unconfirmed steer.",
            expected_turn_id=active_turn["turn_id"],
        )
        store.update_ingress_receipt(
            session["session_id"],
            unconfirmed_id,
            native_steering={
                "adapter_kind": "oar_runtime",
                "session_id": session["session_id"],
                "client_ingress_id": unconfirmed_id,
                "local_turn_id": active_turn["turn_id"],
                "thread_id": thread_id,
                "turn_id": upstream_turn_id,
                "client_message_id": _steering_client_message_id(session["session_id"], unconfirmed_id),
                "queued_turn_id": None,
                "origin": "lark",
            },
        )
        with pytest.raises(RuntimeError, match="live_steering_delivery_unresolved"):
            runtime.steer_active_turn(
                session_id=session["session_id"],
                client_ingress_id=unconfirmed_id,
                message="Unconfirmed steer.",
                expected_turn_id=active_turn["turn_id"],
                origin="lark",
            )
        assert len(fake_client.steers) == 0

        # Case 2: Persisted confirmation bound to a different session/ingress fails closed.
        mismatched_id = "ingress-oar-mismatched"
        store.create_ingress_receipt(
            session["session_id"],
            client_ingress_id=mismatched_id,
            mode="live_steering",
            message="Mismatched steer.",
            expected_turn_id=active_turn["turn_id"],
        )
        store.update_ingress_receipt(
            session["session_id"],
            mismatched_id,
            native_steering={
                "adapter_kind": "oar_runtime",
                "session_id": "other-session-id",
                "client_ingress_id": mismatched_id,
                "local_turn_id": active_turn["turn_id"],
                "thread_id": thread_id,
                "turn_id": upstream_turn_id,
                "client_message_id": _steering_client_message_id(session["session_id"], mismatched_id),
                "queued_turn_id": None,
                "origin": "lark",
                "landed": "steered",
                "delivery_mode": "mid_turn_steer",
            },
        )
        with pytest.raises(RuntimeError, match="live_steering_delivery_unresolved"):
            runtime.steer_active_turn(
                session_id=session["session_id"],
                client_ingress_id=mismatched_id,
                message="Mismatched steer.",
                expected_turn_id=active_turn["turn_id"],
                origin="lark",
            )
        assert len(fake_client.steers) == 0
    finally:
        release_prompt.set()
        finish(runtime, active_turn)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_managed_oar_agy_recovers_once_from_prestart_input_too_large(
    steward,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    """Automatic OAR continuation retries a pre-start input_too_large refusal once without spending duplicate quota."""
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation, managed_retry

    _install_fake_cli(tmp_path, "agy", monkeypatch)
    sid_orig, managed = original(steward)
    storage(steward[1], provider)
    binding = steward[4]
    plan = managed.prepare(binding["binding_id"], session_id=sid_orig)["plan"]
    actor = managed.prepare(
        binding["binding_id"], session_id=sid_orig, expected_plan_id=plan["plan_id"], execute=True,
    )["actor"]
    _, runtime, *_ = steward
    goal = load_goal_from_registry(runtime.registry_path, actor["goal_id"])
    workspace = Path(goal["repo"])
    observation = workspace / "managed-source.txt"
    observation.write_text("ready")
    declaration = [
        sys.executable,
        "-c",
        "from pathlib import Path; assert Path('managed-source.txt').read_text() == 'ready'",
    ]
    todo_id = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        actor["goal_id"],
        "--role",
        "agent",
        "--text",
        "Recover OAR agy-cli prestart oversized prompt once.",
        "--claimed-by",
        actor["agent_id"],
        "--action-kind",
        "validate",
        "--continuation-policy",
        "same_agent_non_delivery",
        "--validation-command-json",
        json.dumps(declaration),
        "--execute",
    )["todo_id"]
    configure_native_goal_check(runtime, actor, todo_id, observation)

    reject_next = {"mode": "prestart_oversize"}
    completion_reply = json.dumps(
        {
            "result_kind": "validated_completion",
            "classification": "implementation",
            "summary": "Completed OAR readiness validation after oversized refusal recovery.",
            "next_action": "Continue verification on next Todo.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "The original task remains current.",
            "work_evidence": ["managed-source.txt contains ready"],
            "validation_evidence": ["Independent validator checked managed-source.txt"],
        }
    )

    class _OversizeThenOkOarClient(_FakeOarClient):
        def prompt_stream(
            self,
            params: Any,
            *,
            on_event: Any,
            timeout: float | None = None,
            launch_guard: Any = None,
        ) -> dict[str, object]:
            mode = reject_next["mode"]
            if mode in ("prestart_oversize", "post_tool_oversize"):
                if launch_guard is not None:
                    with launch_guard():
                        resolved = params() if callable(params) else dict(params)
                else:
                    resolved = params() if callable(params) else dict(params)
                self.prompts.append(dict(resolved))
                session_key = str(resolved.get("sessionKey") or resolved.get("session_key") or "")
                native_id = self._native_ids.get(session_key, "native-agy-1")
                if mode == "post_tool_oversize":
                    on_event({"kind": "tool_call_started", "sessionId": native_id, "agentPath": []})
                return {
                    "ok": True,
                    "session_key": session_key,
                    "native_session_id": native_id,
                    "kind": "rejected",
                    "code": "unsupported",
                    "reason": "input_too_large",
                    "failure": "input_too_large",
                    "loopx_failure": None,
                }
            return super().prompt_stream(
                params,
                on_event=on_event,
                timeout=timeout,
                launch_guard=launch_guard,
            )

    fake_client = _OversizeThenOkOarClient(responses=[completion_reply])
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: fake_client)

    session, _ = runtime.open_session(
        goal_id=actor["goal_id"],
        agent_id="agy-cli",
        work_dir=workspace,
        objective="Execute Goal work via OAR Antigravity",
        channel_id=f"agent.{actor['agent_id']}",
        mode="new",
        managed_agent_id=actor["agent_id"],
    )
    service = ManagedSessionTurn(runtime)
    service.configure_continuation(session["session_id"], agent_id=actor["agent_id"], continue_goal=True)
    managed_actor = service._request(session["session_id"], actor["agent_id"], "preview")["actor"]

    first_pending = continuation.advance_idle_session(service, managed_actor)
    assert first_pending is not None
    first_done = finish(runtime, first_pending)
    first_result = first_done["response"]["native_loopx"]
    assert first_result["ok"] is False
    assert first_result["result_kind"] == "host_failure"
    assert first_result["error_code"] == "input_too_large"
    assert first_result["effects"]["state_written"] is False
    assert first_result["effects"]["quota_spent"] is False

    # A local launch ID exists even when the runtime refused the input.
    assert first_done["upstream_turn_id"]
    runtime.store.compact_completed_events(older_than_hours=0)

    # Cooldown still applies before the bounded pre-commit retry.
    assert continuation.advance_idle_session(service, managed_actor) is None
    monkeypatch.setattr(managed_retry, "timestamp_age_at_least", lambda *a, **kw: True)

    reject_next["mode"] = "ok"
    retry_pending = continuation.advance_idle_session(service, managed_actor)
    assert retry_pending is not None
    assert retry_pending["client_turn_id"] == first_pending["client_turn_id"] + ".precommit-retry"
    retry_done = finish(runtime, retry_pending)
    retry_result = retry_done["response"]["native_loopx"]
    assert retry_result["status"] == "committed", json.dumps(retry_result)
    assert retry_result["result_kind"] == "validated_completion"
    assert retry_result["quota_slot_spend_count"] == 1

    # Next Todo (todo_2): if a tool call already started before failure, retry is refused fail-closed.
    todo_2 = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        actor["goal_id"],
        "--role",
        "agent",
        "--text",
        "Refuse post-tool OAR failure retry fail-closed.",
        "--claimed-by",
        actor["agent_id"],
        "--action-kind",
        "validate",
        "--execute",
    )["todo_id"]
    reject_next["mode"] = "post_tool_oversize"
    second_pending = continuation.advance_idle_session(service, managed_actor)
    assert second_pending is not None
    assert second_pending["loopx_request"]["todo_id"] == todo_2
    second_done = finish(runtime, second_pending)
    assert second_done["response"]["native_loopx"]["error_code"] == "input_too_large"
    runtime.store.compact_completed_events(older_than_hours=0)
    assert continuation.advance_idle_session(service, managed_actor) is None
    assert len(fake_client.prompts) == 3


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("redact_validation", [False, True], ids=["public", "mixed"])
def test_managed_oar_agy_splits_overlong_evidence_and_pins_overflow_without_masking_private_paths(
    steward,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    redact_validation: bool,
) -> None:
    """Reject unsafe work evidence and retain sanitized optional checks beyond the inline budget."""
    import hashlib

    _install_fake_cli(tmp_path, "agy", monkeypatch)
    sid_orig, managed = original(steward)
    storage(steward[1], provider)
    binding = steward[4]
    plan = managed.prepare(binding["binding_id"], session_id=sid_orig)["plan"]
    actor = managed.prepare(
        binding["binding_id"], session_id=sid_orig, expected_plan_id=plan["plan_id"], execute=True,
    )["actor"]
    _, runtime, *_ = steward
    goal = load_goal_from_registry(runtime.registry_path, actor["goal_id"])
    workspace = Path(goal["repo"])
    observation = workspace / "managed-source.txt"
    observation.write_text("ready")
    declaration = [
        sys.executable,
        "-c",
        "from pathlib import Path; assert Path('managed-source.txt').read_text() == 'ready'",
    ]
    todo_id = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        actor["goal_id"],
        "--role",
        "agent",
        "--text",
        "Verify bounded managed evidence normalization on OAR agy-cli.",
        "--claimed-by",
        actor["agent_id"],
        "--action-kind",
        "validate",
        "--continuation-policy",
        "same_agent_non_delivery",
        "--validation-command-json",
        json.dumps(declaration),
        "--execute",
    )["todo_id"]
    configure_native_goal_check(runtime, actor, todo_id, observation)

    overlong_validation = [
        "Verified ABBA checkpoint ablation harness double clean restore parity across six isolated fixture cases; "
        "confirmed deterministic digest equivalence and zero cross-trial state carryover across repeated runs in both file and sqlite backends today.",
        "Executed standalone packaging smoke and verified that bench_ckpt archives exclude untracked scratch outputs; "
        "confirmed restored worktrees match original commit trees byte-for-byte with zero dangling references or stale environment overrides.",
        "Confirmed independent task postcondition command exited zero on clean checkout and preserved expected output invariants.",
        "Checked negative rollback path under simulated interrupted restore; verified zero partial state mutation, clean lock release, "
        "and deterministic error classification across repeated recovery probes.",
        "Verified TypeScript control-plane contract parity across all thirty-two schema test cases; confirmed zero regressions in quota "
        "and turn settlement readback projections.",
        "Validated cold-start and warm-delta context delivery budgets across repeated session resets; confirmed mandatory pinned outcomes "
        "recover byte-for-byte via SHA-256 capture readback without exceeding single-turn prompt limits.",
        "Audited final diff for public boundary safety, DCO trailer presence, and zero residual untracked files across workspace.",
    ]
    assert any(len(item) > 240 for item in overlong_validation)
    assert sum(len(item) for item in overlong_validation) > 1_200

    work_items = [
        "Packaged bench_ckpt archive and double clean restore runner; verified deterministic digest parity across isolated runs "
        "and confirmed clean rollback behavior when fixture preconditions fail during preflight validation checks on fresh trees."
    ]
    private_tail = "sk" + "-" + ("a" * 24)

    def _reply_json(work: list[str] | str, validation: list[str] | str) -> str:
        return json.dumps(
            {
                "result_kind": "validated_completion",
                "classification": "oar_agy_overlong_evidence",
                "summary": "Completed OAR validation with detailed verification bullets.",
                "next_action": "Proceed to next Goal item.",
                "delivery_batch_scale": "implementation",
                "delivery_outcome": "primary_goal_outcome",
                "work_evidence": work,
                "validation_evidence": validation,
                "vision_unchanged_reason": "Validation scope matched the active Goal baseline.",
            }
        )

    checks = overlong_validation.copy()
    expected = [" ".join(s.split()) for s in checks]
    if redact_validation:
        # Detectors may match only a prefix. Neither output may retain a suffix.
        sample = "/".join(("", "Users", "fixture-owner", "private-marker", "result.txt"))
        checks[:0] = [
            "Public check passed. " * 15 + f"file:{sample}",
            "file:" + sample.replace("Users", "home"),
            f'Logged "{sample.replace("fixture-owner", "Example Name")}"',
        ]
        expected[:0] = ["<local-path-redacted>"] * 3
        checks.extend([f"Diagnostic {private_tail}", "Final check passed"])
        expected.extend(["private diagnostic omitted", "Final check passed"])

    # A host may return one paragraph instead of a list. Check the whole
    # paragraph before splitting and keep the original overflow recoverable.
    unsafe = [*overlong_validation, f"Diagnostic {private_tail}"]
    paragraph = " ".join(overlong_validation)
    fake_client = _FakeOarClient(
        responses=[
            _reply_json(unsafe if redact_validation else " ".join(unsafe), []),
            _reply_json(work_items if redact_validation else paragraph, checks if redact_validation else paragraph),
        ]
    )
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: fake_client)

    session, _ = runtime.open_session(
        goal_id=actor["goal_id"],
        agent_id="agy-cli",
        work_dir=workspace,
        objective="Execute Goal work via OAR Antigravity",
        channel_id=f"agent.{actor['agent_id']}",
        mode="new",
        managed_agent_id=actor["agent_id"],
    )
    service = ManagedSessionTurn(runtime)

    # Required work evidence remains strict even beyond the inline limit.
    leaked_turn, created = service.submit(
        session["session_id"], agent_id=actor["agent_id"], operation_id="oar-leak-check", todo_id=todo_id,
    )
    assert created
    leaked_done = finish(runtime, leaked_turn)
    leaked_result = leaked_done["response"]["native_loopx"]
    assert leaked_result["ok"] is False
    assert leaked_result["result_kind"] == "validation_failed"
    assert leaked_result["validation_stage"] == "host_result_contract"
    assert leaked_result["effects"]["quota_spent"] is False

    # Optional validation evidence can be redacted without blocking completion.
    accepted, created = service.submit(
        session["session_id"], agent_id=actor["agent_id"], operation_id="oar-bounded-ok", todo_id=todo_id,
    )
    assert created
    completed = finish(runtime, accepted)
    result = completed["response"]["native_loopx"]
    assert result["status"] == "committed", json.dumps(result)
    assert result["result_kind"] == "validated_completion"
    assert result["validation"]["status"] == "passed"
    host_ev = result["host_evidence"]
    for field in ("work_evidence", "validation_evidence"):
        items = host_ev[field]
        assert 1 <= len(items) <= 8
        assert all(1 <= len(item) <= 240 for item in items)
        assert sum(len(item) for item in items) <= 1_200
    tail_item = host_ev["validation_evidence"][-1]
    assert "... (sha256:" in tail_item and tail_item.endswith(")")
    digest = tail_item.rsplit("(sha256:", 1)[1][:-1]
    captures = [
        p
        for p in (runtime.coordination_runtime_root / "context-delivery").glob("recovery-*/required-context.json")
        if hashlib.sha256(p.read_bytes()).hexdigest() == digest
    ]
    assert len(captures) == 1
    recovered = json.loads(captures[0].read_text())
    assert recovered["turn_key"] == result["receipt"]["turn_key"]
    if redact_validation:
        assert recovered["evidence"]["validation_evidence"] == expected
    else:
        assert recovered["evidence"] == {"work_evidence": [paragraph], "validation_evidence": [paragraph]}
        assert host_ev["work_evidence"][-1].endswith(f"(sha256:{digest})")
    assert result["quota_slot_spend_count"] == 1
    assert private_tail not in json.dumps(host_ev)
    assert "private-marker" not in json.dumps(host_ev)
    assert "private-marker" not in json.dumps(recovered)


def test_oar_adapter_emits_structured_work_steps_and_supports_live_image_steering(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from loopx.chat.attachments import local_image_capabilities, supports_steering_images

    prompt_started = threading.Event()
    release_prompt = threading.Event()
    client = _FakeOarClient(
        capabilities={"images": True, "steer": True},
        prompt_started=prompt_started,
        block_prompt_until=release_prompt,
        stream_events=[
            {"kind": "reasoning", "content": {"kind": "text", "text": "internal thought"}},
            {"kind": "tool_call_started", "callId": "tc-1", "tool": "run_command"},
            {"kind": "tool_call_input", "callId": "tc-1", "input": {"CommandLine": "git status --short"}},
            {"kind": "tool_call_ended", "callId": "tc-1", "result": "ok", "exitCode": 0},
        ],
    )
    adapter = OarChatAdapter.start(
        runtime_id="antigravity",
        display_name="Antigravity CLI",
        work_dir=tmp_path,
        permission_mode="unrestricted_explicit",
        oar_client=client,
    )
    session = {
        "session_id": "sess-img-1",
        "session_mode": "managed_runtime",
        "managed_agent_id": "builder",
        "agent_id": "agy-cli",
        "adapter_kind": "oar_runtime",
        "executor_endpoint_id": "agy-cli",
    }
    controller = SimpleNamespace(lock=threading.RLock(), adapters={"sess-img-1": adapter})
    assert supports_steering_images(session, controller) is True
    assert local_image_capabilities(session, controller) == {"steering_images": True, "input_images": True}

    observed_events: list[tuple[str, dict[str, Any]]] = []
    turn_ids: list[str] = []

    def _run() -> None:
        adapter.start_turn(
            "Check worktree.",
            lambda kind, payload: (
                observed_events.append((kind, dict(payload))),
                turn_ids.append(str(payload["upstream_turn_id"])) if kind == "turn.started" else None,
            ),
        )

    worker = threading.Thread(target=_run)
    worker.start()
    try:
        assert prompt_started.wait(timeout=5.0)
        assert turn_ids
        delivery = adapter.steer_turn(
            "",
            turn_ids[0],
            "img-msg-1",
            attachments=[{"name": "shot.png", "data_url": "data:image/png;base64,AQID"}],
        )
        assert delivery == {
            "turn_id": turn_ids[0],
            "landed": "steered",
            "delivery_mode": "mid_turn_steer",
        }
        assert len(client.steers) == 1
        assert client.steers[0]["require_steer"] is True
        assert client.steers[0]["images"][0]["mediaType"] == "image/png"
    finally:
        release_prompt.set()
        worker.join(timeout=5.0)
        adapter.close_session()

    steps = [
        payload["step"]
        for kind, payload in observed_events
        if kind == "agent.phase" and isinstance(payload.get("step"), dict)
    ]
    cmd_steps = [step for step in steps if step.get("id") == "tc-1"]
    assert [step["state"] for step in cmd_steps] == ["running", "running", "completed"]
    assert cmd_steps[-1]["kind"] == "command"
    assert cmd_steps[-1]["title"] == "git status --short"
    assert cmd_steps[-1]["exit_code"] == 0


def test_slow_startup_records_only_timing_on_success_and_failure(monkeypatch, caplog):
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import startup_timing

    wall = iter([0, 4_999_999_999, 0, 5_000_000_000, 0, 9_000_000_000])
    cpu = iter([0, 0, 9_000_000, 0, 4_000_000])
    monkeypatch.setattr(startup_timing, "time", SimpleNamespace(
        monotonic_ns=wall.__next__, thread_time_ns=cpu.__next__, time_ns=lambda: 10_000_000_000,
    ))
    with startup_timing.slow_startup("quota_guard"):
        pass
    assert not caplog.messages
    with startup_timing.slow_startup("replan_history"):
        pass
    with pytest.raises(ValueError, match="private"):
        with startup_timing.slow_startup("adapter_prepare"):
            raise ValueError("private")
    assert caplog.messages == [
        "Slow Chat startup stage=replan_history end_ms=10000 elapsed_ms=5000 thread_cpu_ms=9 returned=True",
        "Slow Chat startup stage=adapter_prepare end_ms=10000 elapsed_ms=9000 thread_cpu_ms=4 returned=False",
    ]


def test_oar_timeout_classification_distinguishes_idle_hard_and_executor_timeouts(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from loopx.chat import oar_chat_adapter
    from loopx.chat.agent import CodexChatTimeoutError
    from loopx.chat.oar_chat_adapter import OarChatAdapter, classify_oar_timeout
    from loopx.hosts.oar_client import OarHostError

    now = [1000.0]
    monkeypatch.setattr(oar_chat_adapter, "time", SimpleNamespace(monotonic=lambda: now[0]))

    class _TimeoutOarClient:
        def __init__(self, exc: OarHostError, *, advance_sec: float = 0.0, confirm_advance_sec: float = 0.0) -> None:
            self._exc = exc
            self._advance_sec = advance_sec
            self._confirm_advance_sec = confirm_advance_sec

        def ensure_session(self, **_kwargs):
            return {"sessionKey": "oar-timeout-key", "nativeSessionId": "native-timeout-1"}

        def open_session(self, **_kwargs):
            return {"sessionKey": "oar-timeout-key", "nativeSessionId": "native-timeout-1", "model": "agy-model"}

        def prompt_stream(self, *_args, **_kwargs):
            now[0] += self._advance_sec
            raise self._exc

        def session_telemetry(self, *_args, **_kwargs):
            now[0] += self._confirm_advance_sec
            return {"exited": True}

        def abort_turn(self, *_args, **_kwargs):
            return {"ok": True}

    def _adapter(client: _TimeoutOarClient, *, hard_timeout_sec: float | None) -> OarChatAdapter:
        adapter = OarChatAdapter(
            runtime_id="antigravity",
            display_name="Antigravity CLI",
            work_dir=tmp_path,
            session_id="native-timeout-1",
            permission_mode="unrestricted_explicit",
            oar_client=client,
            hard_timeout_sec=hard_timeout_sec,
        )
        adapter._oar_session_key = "oar-timeout-key"
        adapter._launch_guard = nullcontext
        return adapter

    # 1. Explicit oar_idle_timeout -> idle_timeout + "stopped producing activity."
    code, msg = classify_oar_timeout(
        OarHostError("oar_idle_timeout", "OAR prompt stopped producing activity", failure_kind="executor_timeout"),
        label="Antigravity CLI",
        hard_expired=False,
    )
    assert code == "idle_timeout"
    assert msg == "Antigravity CLI turn stopped producing activity."

    # 2. Startup/open/unknown timeouts never leak raw stderr, local paths, or tracebacks.
    raw_startup = (
        "OAR host startup timed out; stderr: Traceback (most recent call last): "
        'File "/data00/home/secret/path/daemon.py", line 42, in main'
    )
    code, msg = classify_oar_timeout(
        OarHostError("oar_host_startup_timeout", raw_startup, failure_kind="executor_timeout"),
        label="Antigravity CLI",
        hard_expired=False,
    )
    assert code == "executor_timeout"
    assert msg == "Antigravity CLI turn timed out while starting the runtime host."
    assert "stderr" not in msg
    assert "/data00" not in msg
    assert "Traceback" not in msg

    code, msg = classify_oar_timeout(
        OarHostError("oar_open_timeout", "secret /home/user/internal detail", failure_kind="executor_timeout"),
        label="Antigravity CLI",
        hard_expired=False,
    )
    assert code == "executor_timeout"
    assert msg == "Antigravity CLI turn timed out while opening the runtime session."
    assert "secret" not in msg and "/home/" not in msg

    code, msg = classify_oar_timeout(
        OarHostError("custom_timeout", "secret /home/user/trace", failure_kind="executor_timeout"),
        label="Antigravity CLI",
        hard_expired=False,
    )
    assert code == "executor_timeout"
    assert msg == "Antigravity CLI turn timed out."
    assert "secret" not in msg and "/home/" not in msg

    # 3. oar_prompt_timeout with NO hard_timeout_sec configured -> sanitized executor_timeout.
    adapter_no_hard = _adapter(
        _TimeoutOarClient(
            OarHostError("oar_prompt_timeout", "OAR prompt connection timed out /data00/secret", failure_kind="executor_timeout")
        ),
        hard_timeout_sec=None,
    )
    with pytest.raises(CodexChatTimeoutError) as exc_exec:
        adapter_no_hard.start_turn("continue", lambda *_args: None)
    assert exc_exec.value.error_code == "executor_timeout"
    assert str(exc_exec.value) == "Antigravity CLI turn timed out waiting for the runtime."
    assert "/data00" not in str(exc_exec.value)
    assert "stopped producing activity" not in str(exc_exec.value)

    # 4. Immediate oar_prompt_timeout WITH hard_timeout_sec=10.0 (deadline in future) -> executor_timeout.
    adapter_before_deadline = _adapter(
        _TimeoutOarClient(
            OarHostError("oar_prompt_timeout", "OAR prompt connection timed out", failure_kind="executor_timeout"),
            advance_sec=0.5,
            confirm_advance_sec=15.0,
        ),
        hard_timeout_sec=10.0,
    )
    with pytest.raises(CodexChatTimeoutError) as exc_before:
        adapter_before_deadline.start_turn("continue", lambda *_args: None)
    assert exc_before.value.error_code == "executor_timeout"
    assert str(exc_before.value) == "Antigravity CLI turn timed out waiting for the runtime."

    # 5. oar_prompt_timeout once deadline IS reached -> hard_timeout.
    adapter_hard = _adapter(
        _TimeoutOarClient(
            OarHostError("oar_prompt_timeout", "OAR prompt timed out", failure_kind="executor_timeout"),
            advance_sec=10.0,
        ),
        hard_timeout_sec=10.0,
    )
    with pytest.raises(CodexChatTimeoutError) as exc_hard:
        adapter_hard.start_turn("continue", lambda *_args: None)
    assert exc_hard.value.error_code == "hard_timeout"
    assert str(exc_hard.value) == "Antigravity CLI turn reached its hard time limit."

    # 6. oar_idle_timeout stays idle_timeout even if clock passed deadline.
    adapter_idle = _adapter(
        _TimeoutOarClient(
            OarHostError("oar_idle_timeout", "OAR prompt stopped producing activity", failure_kind="executor_timeout"),
            advance_sec=12.0,
        ),
        hard_timeout_sec=10.0,
    )
    with pytest.raises(CodexChatTimeoutError) as exc_idle:
        adapter_idle.start_turn("continue", lambda *_args: None)
    assert exc_idle.value.error_code == "idle_timeout"
    assert str(exc_idle.value) == "Antigravity CLI turn stopped producing activity."


def test_oar_codex_chat_timeout_classification_checks_deadline(tmp_path, monkeypatch):
    import time as real_time
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import codex_adapter
    from loopx.chat import oar_codex_chat
    from loopx.chat.agent import CodexChatTimeoutError
    from loopx.hosts import oar_deadline
    from loopx.hosts.oar_client import OarHostError

    now = [2000.0]
    fake_time = SimpleNamespace(monotonic=lambda: now[0], sleep=real_time.sleep)
    monkeypatch.setattr(oar_deadline, "time", fake_time)
    monkeypatch.setattr(oar_codex_chat, "time", fake_time)
    monkeypatch.setattr(codex_adapter, "prepare_native_turn_text", lambda *a, **k: ("hello", None))

    def _run(exc: OarHostError, *, advance_sec: float) -> CodexChatTimeoutError:
        def _fake_guarded(*_args, **_kwargs):
            now[0] += advance_sec
            raise exc

        monkeypatch.setattr(oar_codex_chat, "run_guarded_oar_turn", _fake_guarded)
        session = SimpleNamespace(
            _oar_client=object(),
            _oar_session_key="key-1",
            hard_timeout_sec=10.0,
            idle_timeout_sec=5.0,
            work_dir=tmp_path,
            context_summary="",
            execution_mode=None,
            runtime_profile=None,
            project_context=None,
            sandbox="read-only",
            _public_source_read_context="",
            current_turn_id=None,
            thread_id="thread-1",
        )
        with pytest.raises(CodexChatTimeoutError) as caught:
            oar_codex_chat.send_oar_codex_chat_turn(
                session,
                "hi",
                on_event=None,
                output_schema=None,
                project_collaboration=False,
                on_native_item=None,
                turn_start_guard=None,
                check_running=None,
                reply_image_turn_id=None,
                reply_documents=False,
                envelope_intents=None,
                native_task=False,
                sandbox_policy=None,
                error_cls=RuntimeError,
                timeout_error_cls=CodexChatTimeoutError,
                gate_fn=lambda summary, action: {"summary": summary, "action": action},
            )
        return caught.value

    before = _run(
        OarHostError("oar_prompt_timeout", "stderr Traceback /data00/secret", failure_kind="executor_timeout"),
        advance_sec=0.5,
    )
    assert before.error_code == "executor_timeout"
    assert str(before) == "Codex Chat turn timed out waiting for the runtime."
    assert "/data00" not in str(before)

    expired = _run(
        OarHostError("oar_prompt_timeout", "OAR prompt timed out", failure_kind="executor_timeout"),
        advance_sec=10.0,
    )
    assert expired.error_code == "hard_timeout"
    assert str(expired) == "Codex Chat turn reached its hard time limit."

    idle = _run(
        OarHostError("oar_idle_timeout", "OAR prompt stopped producing activity", failure_kind="executor_timeout"),
        advance_sec=12.0,
    )
    assert idle.error_code == "idle_timeout"
    assert str(idle) == "Codex Chat turn stopped producing activity."

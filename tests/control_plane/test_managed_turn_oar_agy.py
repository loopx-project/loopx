"""Tests for Slice 2a + 2b: Core managed turns and steering on OAR Antigravity (agy-cli)."""
from __future__ import annotations

from contextlib import closing, contextmanager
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
from loopx.chat_agent import CodexChatAgentError
from loopx.chat_runtime import ChatRuntimeController
from loopx.chat_store import ChatSessionStore
from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
from loopx.hosts.oar_client import OarHostError

from test_native_steward_managed_mode import original, storage
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, configure_native_goal_check

steward = steward_fixture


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
    ) -> None:
        self.responses = list(responses or ["Ready."])
        self.steer_landed = steer_landed
        self.steer_error = steer_error
        self.block_prompt_until = block_prompt_until
        self.prompt_started = prompt_started
        self.opens: list[dict[str, object]] = []
        self.prompts: list[dict[str, object]] = []
        self.steers: list[dict[str, object]] = []
        self.closed: list[str] = []
        self.live_sessions: set[str] = set()
        self._native_ids: dict[str, str] = {}

    def open_session(self, params: dict[str, object], **_kwargs: object) -> dict[str, object]:
        self.opens.append(dict(params))
        key = f"oar-sess-{len(self.opens)}"
        native_id = str(params.get("resume") or f"native-agy-{len(self.opens)}")
        self.live_sessions.add(key)
        self._native_ids[key] = native_id
        return {
            "session_key": key,
            "native_session_id": native_id,
            "model": params.get("model") or "gemini-4-argon",
            "effort": params.get("effort") or "high",
        }

    def prompt_stream(
        self,
        params: Any,
        *,
        on_event: Any,
        timeout: float | None = None,
        launch_guard: Any = None,
    ) -> dict[str, object]:
        if launch_guard is not None:
            with launch_guard():
                resolved = params() if callable(params) else dict(params)
        else:
            resolved = params() if callable(params) else dict(params)
        self.prompts.append(dict(resolved))
        if self.prompt_started is not None:
            self.prompt_started.set()
        if self.block_prompt_until is not None:
            assert self.block_prompt_until.wait(timeout=10.0)
        session_key = str(resolved.get("sessionKey") or resolved.get("session_key") or "")
        native_id = self._native_ids.get(session_key, "native-agy-1")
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
    ) -> dict[str, object]:
        self.steers.append({
            "session_key": session_key,
            "input": text,
            "input_id": input_id,
            "expected_turn_id": expected_turn_id,
            "require_steer": require_steer,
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
        }

    def close_session(self, session_key: str, **_kwargs: object) -> None:
        self.live_sessions.discard(session_key)
        self.closed.append(session_key)


def _install_fake_cli(tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    binary = tmp_path / (f"{name}.exe" if sys.platform == "win32" else name)
    binary.touch(mode=0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    return binary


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

    # Re-opening / resuming the persisted managed session preserves unrestricted_explicit.
    runtime.adapters.pop(session["session_id"]).close_session()
    adapter = runtime._ensure_adapter(session, work_dir=workspace, objective="Resume managed agy-cli")
    assert isinstance(adapter, OarChatAdapter)
    assert adapter.permission_mode == "unrestricted_explicit"
    assert fake_client.opens[1]["permissionMode"] == "unrestricted_explicit"
    assert fake_client.opens[1]["resume"] == session["upstream_thread_id"]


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


def test_oar_chat_adapter_native_task_turn_enforces_guard_and_honest_unrestricted_disclosure(
    tmp_path: Path,
) -> None:
    client = _FakeOarClient(responses=['{"result_kind": "wait", "summary": "Observed."}'])
    adapter = OarChatAdapter.start(
        runtime_id="antigravity",
        display_name="Antigravity CLI",
        work_dir=tmp_path,
        permission_mode="unrestricted_explicit",
        oar_client=client,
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
        assert guard_events == ["enter", "exit"]
        assert len(client.prompts) == 1
        assert client.prompts[0]["input"] == "RAW_NATIVE_PROMPT"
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


@pytest.mark.parametrize("provider,endpoint,runtime_id", [
    ("file", "agy-cli", "antigravity"), ("sqlite", "agy-cli", "antigravity"),
    ("sqlite", "pi", "pi"), ("sqlite", "opencode", "opencode"),
])
def test_managed_session_turn_executes_and_commits_on_oar(
    steward, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, endpoint: str, runtime_id: str,
) -> None:
    from loopx.configure_goal import configure_goal
    from loopx.cli_commands import turn as turn_command
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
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
    observation_result = {
        "result_kind": "wait", "classification": "observation",
        "summary": "Observed the source.", "next_action": "Validate it.",
    }
    fake_client = _FakeOarClient(responses=[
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

    # Initial interactive turn works on the same managed OAR session.
    initial_turn, _ = runtime.submit_turn(
        session_id=session["session_id"],
        client_turn_id="initial-agy-question",
        message="Confirm workspace readiness.",
        work_dir=workspace,
        objective="Execute Goal work via OAR Antigravity",
    )
    assert finish(runtime, initial_turn)["status"] == "completed"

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
        "--validation-command-json", json.dumps(declaration), "--execute",
    )
    todo_id = added["todo_id"]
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

    accepted, created = service.submit(
        session["session_id"],
        agent_id=actor["agent_id"],
        operation_id="oar-op-1",
        todo_id=todo_id,
    )
    assert created
    completed = finish(runtime, accepted)
    result = completed["response"]["native_loopx"]
    assert result["status"] == "committed", json.dumps(result)
    assert result["effects"]["host_invoked"] is True
    assert result["effects"]["quota_spent"] is True
    assert result["validation"]["status"] == "passed"
    assert len(fake_client.prompts) == prompt_count_before + 2

    cold, warm = [str(row["input"]) for row in fake_client.prompts[-2:]]
    assert "Turn request:" in cold and '"context_read":' in cold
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

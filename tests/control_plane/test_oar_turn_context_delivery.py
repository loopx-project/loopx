"""Offline parity verification of OAR native Turn context delivery vs generic-cli.

Exercises real-shaped sanitized Turn requests with an offline OAR client (zero
model spend, zero live agent/AGY launch):
- private readable snapshot requires identity + byte digest for progressive readback
- same-epoch warm Turn reuses confirmed delivered sections with strictly smaller bytes
- compaction rotates the persisted OAR epoch and re-baselines the next Turn
- insufficient permission / reachability cleanly falls back to full inline context
"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)
from loopx.control_plane.turn_driver.decision_capture import prepare_turn_decision_capture
from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
from loopx.control_plane.turn_driver.host_candidate import (
    build_result as build_host_result,
    extract_turn_authority,
    parse_model_json,
    render_prompt,
)
from loopx.control_plane.quota.turn_envelope import turn_host_lineage
from loopx.control_plane.turn_driver.codex_sessions import _session_path
from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
from loopx.control_plane.turn_driver.oar_turn_host import (
    oar_turn_session_file, run_oar_turn_host,
)
from loopx.hosts.oar_client import OarHostError


@pytest.fixture(scope="module", autouse=True)
def _shared_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "oar-turn-ctx-delivery-sqlite"):
        yield


CANDIDATE = {
    "result_kind": "validated_progress",
    "classification": "offline_oar_parity",
    "summary": "Verified offline OAR context delivery parity.",
    "recommended_action": "Continue next work item.",
    "next_action": "Proceed to next bounded step.",
    "delivery_batch_scale": "single_surface",
    "delivery_outcome": "outcome_progress",
    "path_delta_mode": "unchanged",
    "vision_unchanged_reason": "Offline parity validation turn.",
    "work_evidence": ["Verified offline artifact"],
    "validation_evidence": ["Offline parity check passed"],
}


def _fixture_module():
    path = Path(__file__).resolve().parents[2] / "examples/loopx-turn-codex-cli-e2e-smoke.py"
    spec = importlib.util.spec_from_file_location("oar_context_parity_fixture", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _OfflineOarClient:
    """Minimal offline OAR client recording exact prompt bytes and emitting optional compaction."""

    def __init__(self, *, native_session_id: str) -> None:
        self.native_session_id = native_session_id
        self.sent_prompts: list[str] = []
        self.first_events: list[dict[str, Any]] = []
        self.emit_compaction_on_turns: set[int] = set()
        self.timeout_after_compaction_turns: set[int] = set()
        self.closed_session_keys: list[str] = []

    def open_session(self, params: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        return {
            "session_key": "sk-oar-offline",
            "native_session_id": params.get("resume") or self.native_session_id,
        }

    def prompt_stream(
        self,
        params: dict[str, Any],
        *,
        on_event=None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        turn_index = len(self.sent_prompts) + 1
        prompt_text = str(params.get("input") or "")
        self.sent_prompts.append(prompt_text)
        if turn_index == 1 and on_event is not None:
            for event in self.first_events:
                on_event(event)
        if on_event is not None and turn_index in self.emit_compaction_on_turns:
            on_event({"kind": "context_compaction", "turn_id": params.get("turn_id")})
        if turn_index in self.timeout_after_compaction_turns:
            raise OarHostError("executor_timeout", "simulated stream timeout after compaction", failure_kind="executor_timeout")
        return {
            "kind": "ended",
            "outcome": {"kind": "completed"},
            "native_session_id": self.native_session_id,
            "text": json.dumps(CANDIDATE),
        }

    def close_session(self, session_key: str = "", *_args: Any, **_kwargs: Any) -> None:
        self.closed_session_keys.append(str(session_key))


class _Turns:
    """Plan through the real CLI and send the captured request through the OAR host."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        fixture = _fixture_module()
        project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=6)
        state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
        summary = parse_active_state_todos(state.read_text(encoding="utf-8"), state_path=state, item_limit=None)
        initialize_canonical_authority(
            runtime,
            fixture.GOAL_ID,
            build_todo_runtime_shadow_projection(
                goal_id=fixture.GOAL_ID,
                handoff_mode="soft_claim",
                todos=summary["agent_todos"]["items"],
            ),
            state_path=state,
            provider="sqlite",
        )
        self.tmp_path = tmp_path
        self.fixture, self.project, self.runtime, self.registry = fixture, project, runtime, registry

    def plan(self, tid: str, action: str = "resume") -> dict[str, Any]:
        fixture, runtime, registry = self.fixture, self.runtime, self.registry
        code, plan = fixture._run_cli([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", "turn", "plan",
            "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID, "--turn-instance-id", tid,
            "--host", "generic-cli", "--iteration-context", "fresh", "--execution-mode", "isolated-headless",
            "--include-transaction-detail",
        ])
        assert code == 0, plan
        captured = prepare_turn_decision_capture(
            copy.deepcopy(plan),
            journal_path=self.tmp_path / tid / "journal.json",
            decision=plan["work_contract"],
            existing_journal=False,
        )
        req = build_loopx_turn_host_request(captured)
        req["session"] = {
            **(req.get("session") or {}),
            "action": action,
            "context_policy": {"mode": "fresh" if action == "start_new" else "resume", "binding_scope": "todo"},
        }
        return req

    def run(self, request: dict[str, Any], client: Any, *, root: Path | None = None) -> dict[str, Any]:
        return run_oar_turn_host(
            request, runtime_id="codex", runtime_root=root or self.runtime, project=self.project,
            permission_mode="read_only", oar_client=client,
        )


@pytest.fixture
def private_turns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Turns:
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("private capture context-read requires POSIX")
    monkeypatch.setattr("loopx.control_plane.turn_driver.native_context_profile.private_capture_supported", lambda: True)
    return _Turns(tmp_path, monkeypatch)


def test_codex_compaction_crosses_the_oar_transport(private_turns: _Turns) -> None:
    """Use the real OAR transport and projection with a local app-server fixture."""
    from loopx.hosts.oar_client import OarSessionClient
    from tests.control_plane.test_oar_phase3_integration import _write_fake_direct_codex_app_server

    turns = private_turns
    log = turns.tmp_path / "rpc.jsonl"
    client = OarSessionClient(runtime_dir=turns.tmp_path / "oar")
    requests = []
    try:
        for step in (1, 2, 3, 4):
            items = [{"type": "contextCompaction", "text": ""}] if step == 2 else []
            executable = _write_fake_direct_codex_app_server(
                turns.tmp_path, log, answer_items=[*items, {"text": json.dumps(CANDIDATE)}],
            )
            request = turns.plan(f"projected-{step}", "start_new" if step == 1 else "resume")
            requests.append(request)
            result = run_oar_turn_host(
                request, runtime_id="codex", runtime_root=turns.runtime, project=turns.project,
                permission_mode="read_only", executable_path=str(executable), oar_client=client,
            )
            assert result["result_kind"] == "validated_progress"
    finally:
        client.shutdown()
        client.close_transport()
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    inputs = [call["params"] for call in calls if call["method"] == "turn/start"]
    assert len(inputs) == 4 and {p["threadId"] for p in inputs} == {"direct-thread-1"}
    first, warm, rebuilt, resumed = [p["input"][0]["text"] for p in inputs]
    assert first == render_prompt(extract_turn_authority(requests[0]))
    assert '"mode":"delta"' in warm and len(warm.encode()) < len(first.encode())
    assert rebuilt == render_prompt(extract_turn_authority(requests[2]))
    assert '"mode":"delta"' in resumed and len(resumed.encode()) < len(rebuilt.encode())


def test_oar_turn_context_delivery_offline_parity_with_generic_cli(private_turns: _Turns, monkeypatch):
    """Compare generic-cli vs OAR across cold, warm same-epoch delta, post-compaction re-baseline, and fallback."""
    turns = private_turns
    client = _OfflineOarClient(native_session_id="oar-sess-parity-01")
    # None of these events may invalidate the next root prompt.
    completion = {"sessionId": client.native_session_id, "agentPath": [], "kind": "compaction_ended", "outcome": "completed"}
    client.first_events = [
        {**completion, "agentPath": ["child"]}, {**completion, "sessionId": "other"},
        {**completion, "outcome": "aborted"}, {**completion, "outcome": "failed"},
        {**completion, "kind": "compaction_started"},
        {"kind": "compaction_ended", "outcome": "completed"},
        {"kind": "tool_result", "payload": {"kind": "context_compaction"}},
    ]
    client.emit_compaction_on_turns.add(2)

    # Cold prompts and validated results must match generic CLI exactly.
    req1 = turns.plan("oar-parity-t1", "start_new")
    generic_prompt_1 = render_prompt(extract_turn_authority(req1))
    generic_result_1 = build_host_result(req1, parse_model_json(json.dumps(CANDIDATE)), host_name="generic-cli")
    oar_result_1 = turns.run(req1, client)
    assert oar_result_1 == generic_result_1
    t1_bytes = len(client.sent_prompts[0].encode("utf-8"))
    assert client.sent_prompts[0] == generic_prompt_1

    # Read back the private packet selected by the actual session cursor.
    cursor, = (turns.runtime / "context-delivery").rglob("session.json")
    saved = json.loads(cursor.read_bytes())
    assert saved["session_id"] == client.native_session_id
    source = saved["source_recovery"]
    path = Path(source["path"])
    assert path.resolve().is_relative_to(turns.runtime.resolve())
    assert path.stat().st_mode & 0o077 == 0
    assert hashlib.sha256(path.read_bytes()).hexdigest() == source["sha256"]

    # The warm prompt uses a smaller delta, followed by a compaction event.
    req2 = turns.plan("oar-parity-t2")
    generic_prompt_2 = render_prompt(extract_turn_authority(req2))
    oar_result_2 = turns.run(req2, client)
    assert oar_result_2["result_kind"] == "validated_progress"
    t2_prompt = client.sent_prompts[1]
    t2_bytes = len(t2_prompt.encode("utf-8"))
    generic_t2_bytes = len(generic_prompt_2.encode("utf-8"))
    assert '"mode":"delta"' in t2_prompt
    assert '"continuity_basis":"captured_file"' in t2_prompt
    assert "recovery" in t2_prompt
    assert t2_bytes < t1_bytes
    assert t2_bytes < generic_t2_bytes

    # Send one full baseline after compaction, then resume deltas.
    req3 = turns.plan("oar-parity-t3")
    generic_prompt_3 = render_prompt(extract_turn_authority(req3))
    oar_result_3 = turns.run(req3, client)
    assert oar_result_3["result_kind"] == "validated_progress"
    t3_prompt = client.sent_prompts[2]
    t3_bytes = len(t3_prompt.encode("utf-8"))
    assert '"mode":"delta"' not in t3_prompt
    assert t3_prompt == generic_prompt_3

    req4 = turns.plan("oar-parity-t4")
    oar_result_4 = turns.run(req4, client)
    assert oar_result_4["result_kind"] == "validated_progress"
    assert '"mode":"delta"' in client.sent_prompts[3]
    assert len(client.sent_prompts[3].encode("utf-8")) < t3_bytes

    # Neither unavailable private captures nor disabled delivery may send a delta.
    capability = "loopx.control_plane.turn_driver.native_context_profile.private_capture_supported"
    for available in (False, True):
        monkeypatch.setattr(capability, lambda: available)
        if available:
            monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
        request = turns.plan(f"oar-fallback-{available}")
        assert turns.run(request, client)["result_kind"] == "validated_progress"
        assert client.sent_prompts[-1] == render_prompt(extract_turn_authority(request))


def test_oar_turn_host_pre_prompt_failure_preserves_error_and_closes_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    turns = _Turns(tmp_path, monkeypatch)
    _bound_session(turns)

    class WrongSession(_OfflineOarClient):
        def open_session(self, params, **kwargs):
            return super().open_session({}, **kwargs)

    client = WrongSession(native_session_id="different-native-id")
    req_resume = turns.plan("oar-pre-fail-1")
    with pytest.raises(BuiltInHostError) as exc_info:
        turns.run(req_resume, client)
    assert exc_info.value.failure_kind == "contract_rejected"
    assert "did not resume" in str(exc_info.value)
    assert len(client.closed_session_keys) == 1

    req_fresh = turns.plan("oar-pre-fail-2", "start_new")
    blocked_runtime = tmp_path / "blocked-runtime"
    blocked_runtime.write_text("not-a-directory", encoding="utf-8")
    with pytest.raises(OSError):
        turns.run(req_fresh, client, root=blocked_runtime)
    assert len(client.closed_session_keys) == 2
    assert not client.sent_prompts


@pytest.mark.parametrize("signal", ["compacted", "compaction_observed", "projected"])
def test_compaction_warms_again_after_one_full_delivery(
    private_turns: _Turns, monkeypatch: pytest.MonkeyPatch, signal: str,
) -> None:
    turns = private_turns
    client, _ = _bound_session(turns)
    prompt = client.prompt_stream

    def compact(params, *, on_event, **kwargs):
        result = prompt(params, on_event=on_event, **kwargs)
        if signal == "projected":
            on_event({"sessionId": client.native_session_id, "agentPath": [],
                      "kind": "compaction_ended", "outcome": "completed"})
        else:
            result[signal] = True
        return result

    with monkeypatch.context() as patch:
        patch.setattr(client, "prompt_stream", compact)
        turns.run(turns.plan("oar-compact"), client)
    assert '"mode":"delta"' in client.sent_prompts[-1]
    assert _resume_in_new_process(turns, client.native_session_id) == "full"
    turns.run(turns.plan("oar-warm"), client)
    assert '"mode":"delta"' in client.sent_prompts[-1]


def test_reused_native_thread_starts_cold_when_goal_instance_changes(private_turns: _Turns) -> None:
    turns = private_turns
    client = _OfflineOarClient(native_session_id="same-thread")
    # Exercise delivery independently of the launch gate. Reusing a native id
    # must never allow a baseline from the previous lifetime of a named Goal.
    for i, instance in enumerate("aabba"):
        request = turns.plan(f"lifetime-{i}", "resume" if i else "start_new")
        request["goal_ref"] = {"goal_id": turns.fixture.GOAL_ID, "goal_instance_id": "ginst_" + instance * 32}
        turns.run(request, client)
        prompt = client.sent_prompts[-1]
        if i in (1, 3):
            assert '"continuity_basis":"captured_file"' in prompt
        else:
            assert "Turn request:" in prompt and '"continuity_basis":"captured_file"' not in prompt


@pytest.mark.parametrize("epoch", [None, "corrupt"])
def test_missing_or_invalid_epoch_keeps_native_session_and_starts_cold(
    private_turns: _Turns, epoch: str | None,
) -> None:
    client, path = _bound_session(private_turns)
    document = json.loads(path.read_text())
    if epoch is None:
        document.pop("context_epoch")
    else:
        document["context_epoch"] = epoch
    path.write_text(json.dumps(document))
    assert _resume_in_new_process(private_turns, client.native_session_id) == "full"


@pytest.mark.parametrize("failed_write", [1, 2])
def test_binding_write_failure_never_confirms_an_unacknowledged_delivery(
    private_turns: _Turns, monkeypatch: pytest.MonkeyPatch, failed_write: int,
) -> None:
    turns = private_turns
    client, path = _bound_session(turns)
    before = path.read_bytes()
    publish, writes = os.replace, 0

    def fail_write(source, target, **kwargs):
        nonlocal writes
        if Path(target) == path:
            writes += 1
            if writes == failed_write:
                raise PermissionError("binding unavailable")
        return publish(source, target, **kwargs)

    req = turns.plan("oar-publish-error")
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_write)
        with pytest.raises(PermissionError, match="binding unavailable"):
            turns.run(req, client)
    assert len(client.closed_session_keys) == 2
    assert len(client.sent_prompts) == failed_write
    if failed_write == 1:
        assert path.read_bytes() == before
    else:
        assert '"mode":"delta"' in client.sent_prompts[-1]
    assert _resume_in_new_process(turns, client.native_session_id) == ("delta" if failed_write == 1 else "full")


def _bound_session(turns: _Turns) -> tuple[_OfflineOarClient, Path]:
    client = _OfflineOarClient(native_session_id="oar-compacting")
    first = turns.plan("oar-first", "start_new")
    turns.run(first, client)
    binding = _session_path(turns.runtime, turn_host_lineage(first), "todo", session_file=oar_turn_session_file("codex"))
    assert binding.is_file()
    return client, binding


def _resume_in_new_process(turns: _Turns, native_id: str) -> str:
    req = turns.plan("oar-process-resume")
    proc = subprocess.run(
        [sys.executable, "-c", (
            "from tests.control_plane.test_oar_turn_context_delivery import _probe_resume; _probe_resume()"
        )],
        input=json.dumps([req, str(turns.project), str(turns.runtime), native_id]),
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


def _probe_resume() -> None:
    req, project, runtime, expected = json.load(sys.stdin)

    class GuardClient(_OfflineOarClient):
        def open_session(self, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            assert params["resume"] == expected
            return super().open_session(params, **kwargs)

    client = GuardClient(native_session_id=expected)
    run_oar_turn_host(
        req, runtime_id="codex", runtime_root=Path(runtime), project=Path(project),
        permission_mode="read_only", oar_client=client,
    )
    sent, = client.sent_prompts
    if sent == render_prompt(extract_turn_authority(req)):
        print("full")
    else:
        assert '"mode":"delta"' in sent
        print("delta")


@pytest.mark.parametrize("fault", ["runtime", "context", "missing", "replacement"])
def test_compaction_timeout_survives_storage_loss_and_restart(
    private_turns: _Turns, monkeypatch: pytest.MonkeyPatch, fault: str,
) -> None:
    """A storage failure after dispatch must not make the sent delta reusable."""
    from contextlib import ExitStack

    turns = private_turns
    client, binding = _bound_session(turns)
    prompt = client.prompt_stream
    runtime = turns.runtime
    storage = runtime / "context-delivery"
    session_id = client.native_session_id
    replacement = None
    client.timeout_after_compaction_turns.add(2)

    def fail(params, *, on_event, **kwargs):
        nonlocal session_id, replacement
        on_event({"sessionId": client.native_session_id, "agentPath": [],
                  "kind": "compaction_ended", "outcome": "completed"})
        try:
            return prompt(params, on_event=on_event, **kwargs)
        except OarHostError:
            if fault == "replacement":
                session_id = "oar-fresh-B"
                turns.run(turns.plan("oar-replace", "start_new"), _OfflineOarClient(native_session_id=session_id))
                replacement = binding.read_bytes()
            if fault == "missing":
                original = runtime / "detached"
                storage.rename(original)
                restore.callback(original.rename, storage)
                storage.write_text("unavailable")
                restore.callback(storage.unlink)
            else:
                root = runtime if fault == "runtime" else storage
                for path in [root, *root.rglob("*")]:
                    if not path.is_symlink():
                        mode = path.stat().st_mode & 0o777
                        restore.callback(path.chmod, mode)
                        path.chmod(mode & ~0o222)
            raise

    monkeypatch.setattr(client, "prompt_stream", fail)
    request = turns.plan("oar-timeout")
    with ExitStack() as restore, pytest.raises(BuiltInHostError) as caught:
        turns.run(request, client)
    assert caught.value.failure_kind == "executor_timeout"
    assert len(client.closed_session_keys) == 2
    assert '"mode":"delta"' in client.sent_prompts[1]
    if replacement is not None:
        assert binding.read_bytes() == replacement
    mode = _resume_in_new_process(turns, session_id)
    assert mode == ("delta" if replacement else "full")

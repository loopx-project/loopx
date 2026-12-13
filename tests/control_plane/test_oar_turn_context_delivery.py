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
    isolate_sqlite_runtime,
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
from loopx.control_plane.turn_driver import oar_turn_host as oar_host_mod
from loopx.control_plane.turn_driver.codex_sessions import _session_path
from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
from loopx.control_plane.turn_driver.oar_turn_host import (
    _oar_epoch_state_path, oar_turn_session_file, run_oar_turn_host,
)
from loopx.hosts.oar_client import OarHostError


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

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, turn_count: int = 6) -> None:
        isolate_sqlite_runtime(tmp_path, monkeypatch)
        monkeypatch.setattr(oar_host_mod, "_UNCONFIRMED_COMPACTION_EPOCHS", set())
        fixture = _fixture_module()
        project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=turn_count)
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


def _read_only_context(runtime: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context_root = (runtime / "context-delivery").resolve()
    orig_write_text = Path.write_text
    orig_unlink = Path.unlink

    def _ro_write(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
        if self.resolve(strict=False).is_relative_to(context_root):
            raise PermissionError("simulated read-only context-delivery store")
        return orig_write_text(self, data, *args, **kwargs)

    def _ro_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.resolve(strict=False).is_relative_to(context_root):
            raise PermissionError("simulated read-only context-delivery store")
        return orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", _ro_write)
    monkeypatch.setattr(Path, "unlink", _ro_unlink)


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


def test_oar_turn_context_delivery_offline_parity_with_generic_cli(tmp_path: Path, monkeypatch):
    """Compare generic-cli vs OAR across cold, warm same-epoch delta, post-compaction re-baseline, and fallback."""
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("private capture context-read requires POSIX")
    turns = _Turns(tmp_path, monkeypatch)
    runtime = turns.runtime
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

    # Verify private snapshot on disk has identity + byte digest for progressive readback.
    capture_files = [
        p for p in (runtime / "context-delivery").rglob("*.json") if p.parent.name != "oar-epochs"
    ]
    assert capture_files, "expected private context-delivery capture snapshot on disk"
    serialized_captures = [p.read_text(encoding="utf-8") for p in capture_files]
    assert any("context_digest" in raw or "sha256" in raw for raw in serialized_captures)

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

    # Both unavailable and disabled delivery must match the full inline prompt.
    capability = "loopx.control_plane.turn_driver.native_context_profile.private_capture_supported"
    monkeypatch.setattr(capability, lambda: False)
    req5 = turns.plan("oar-parity-t5")
    generic_prompt_5 = render_prompt(extract_turn_authority(req5))
    oar_result_5 = turns.run(req5, client)
    assert oar_result_5["result_kind"] == "validated_progress"
    assert '"mode":"delta"' not in client.sent_prompts[4]
    assert client.sent_prompts[4] == generic_prompt_5

    monkeypatch.setattr(capability, lambda: True)
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    req6 = turns.plan("oar-parity-t6")
    generic_prompt_6 = render_prompt(extract_turn_authority(req6))
    turns.run(req6, client)
    assert '"mode":"delta"' not in client.sent_prompts[5]
    assert client.sent_prompts[5] == generic_prompt_6


def test_oar_turn_host_pre_prompt_failure_preserves_error_and_closes_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-prompt resume mismatch or binding write failure must not raise UnboundLocalError or leak the OAR session."""
    turns = _Turns(tmp_path, monkeypatch, turn_count=2)
    closed_sessions: list[str] = []
    prompt_calls = 0
    seed_req = turns.plan("oar-pre-fail-seed", "start_new")
    turns.run(seed_req, _OfflineOarClient(native_session_id="expected-native-id"))

    class _FakeOarClient:
        def __init__(self, returned_native_id: str) -> None:
            self._returned_native_id = returned_native_id

        def open_session(self, _params: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
            return {"session_key": "sess-key-1", "native_session_id": self._returned_native_id}

        def prompt_stream(self, _params: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
            nonlocal prompt_calls
            prompt_calls += 1
            raise AssertionError("prompt_stream must not run on pre-prompt failure")

        def close_session(self, session_key: str, **_kwargs: Any) -> None:
            closed_sessions.append(session_key)

    req_resume = turns.plan("oar-pre-fail-1")
    with pytest.raises(BuiltInHostError) as exc_info:
        turns.run(req_resume, _FakeOarClient("different-native-id"))
    assert exc_info.value.failure_kind == "contract_rejected"
    assert "did not resume" in str(exc_info.value)
    assert closed_sessions == ["sess-key-1"]

    closed_sessions.clear()
    req_fresh = turns.plan("oar-pre-fail-2", "start_new")
    blocked_runtime = tmp_path / "blocked-runtime"
    blocked_runtime.write_text("not-a-directory", encoding="utf-8")
    with pytest.raises(OSError):
        turns.run(req_fresh, _FakeOarClient("native-fresh-1"), root=blocked_runtime)
    assert closed_sessions == ["sess-key-1"]
    assert prompt_calls == 0



@pytest.mark.parametrize(
    "signal_mode",
    ["stream_event", "terminal_compacted", "terminal_compaction_observed"],
)
def test_oar_compaction_epoch_write_failure_forces_full_baseline_or_fails_closed(
    signal_mode: str,
    private_turns: _Turns,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unwritable compaction epoch must never emit a pre-compaction delta on the resumed Turn."""
    turns, runtime = private_turns, private_turns.runtime

    # Case 1: epoch path occupied by a directory -> write raises IsADirectoryError;
    # baseline invalidation + fail-closed epoch read guarantees Turn 3 sends full baseline.
    session_id = f"oar-sess-block-{signal_mode}"
    client = _OfflineOarClient(native_session_id=session_id)
    if signal_mode == "stream_event":
        client.emit_compaction_on_turns.add(2)
    req1 = turns.plan("oar-dir-t1", "start_new")
    turns.run(req1, client)
    epoch_path = _oar_epoch_state_path(runtime, "codex", session_id)
    orig_prompt_stream = client.prompt_stream

    def _prompt_stream_block_epoch(params: dict[str, Any], *, on_event=None, **kwargs: Any) -> dict[str, Any]:
        res = orig_prompt_stream(params, on_event=on_event, **kwargs)
        turn_num = len(client.sent_prompts)
        if turn_num in {2, 4}:
            if signal_mode == "terminal_compacted":
                res = {**res, "compacted": True}
            elif signal_mode == "terminal_compaction_observed":
                res = {**res, "compaction_observed": True}
            if turn_num == 2:
                epoch_path.mkdir(parents=True, exist_ok=True)
        return res

    monkeypatch.setattr(client, "prompt_stream", _prompt_stream_block_epoch)

    req2 = turns.plan("oar-dir-t2")
    turns.run(req2, client)
    assert '"mode":"delta"' in client.sent_prompts[1]

    req3 = turns.plan("oar-dir-t3")
    generic_prompt_3 = render_prompt(extract_turn_authority(req3))
    turns.run(req3, client)
    assert '"mode":"delta"' not in client.sent_prompts[2]
    assert client.sent_prompts[2] == generic_prompt_3

    # Case 2: both epoch write AND baseline removal fail -> closes session cleanly and raises recoverable error.
    client.closed_session_keys.clear()
    if signal_mode == "stream_event":
        client.emit_compaction_on_turns.add(4)
    monkeypatch.setattr(
        "loopx.control_plane.turn_driver.oar_turn_host._invalidate_oar_context_baseline",
        lambda *_a, **_kw: False,
    )
    req4 = turns.plan("oar-dir-t4")
    with pytest.raises(BuiltInHostError, match="compaction observed"):
        turns.run(req4, client)
    assert client.closed_session_keys == ["sk-oar-offline"]


@pytest.mark.parametrize("clear_in_memory_taint", [False, True], ids=["same_process", "cross_process_restart"])
def test_oar_double_invalidation_failure_with_readable_epoch_forces_full_baseline_on_reopen(
    private_turns: _Turns, monkeypatch: pytest.MonkeyPatch, clear_in_memory_taint: bool
) -> None:
    """When both epoch write and cursor unlink fail while the old epoch remains readable, reopening forces full baseline."""
    turns, runtime = private_turns, private_turns.runtime
    session_id = "oar-double-fail-readable-epoch"
    client = _OfflineOarClient(native_session_id=session_id)

    # Turn 1: normal compaction creates a real readable 0o600 epoch marker on disk.
    client.emit_compaction_on_turns.add(1)
    req1 = turns.plan("oar-df-t1", "start_new")
    turns.run(req1, client)
    epoch_path = _oar_epoch_state_path(runtime, "codex", session_id)
    assert epoch_path.is_file()
    initial_epoch_doc = epoch_path.read_text(encoding="utf-8")

    # Turn 2: full baseline persisted against the readable epoch marker.
    req2 = turns.plan("oar-df-t2")
    turns.run(req2, client)
    assert '"mode":"delta"' not in client.sent_prompts[1]

    # Turn 3: hot delta observes compaction; BOTH epoch write AND cursor unlink fail while epoch stays readable.
    client.emit_compaction_on_turns.add(3)
    orig_write_text = Path.write_text

    def _fail_epoch_write(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
        if self == epoch_path:
            raise PermissionError("simulated read-only epoch marker")
        return orig_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", _fail_epoch_write)
    monkeypatch.setattr(oar_host_mod, "_invalidate_oar_context_baseline", lambda *_a, **_kw: False)

    req3 = turns.plan("oar-df-t3")
    with pytest.raises(BuiltInHostError, match="compaction observed") as exc_info:
        turns.run(req3, client)
    assert exc_info.value.native_session_sha256 is None
    assert '"mode":"delta"' in client.sent_prompts[2]
    # The stored epoch is readable but stale.
    assert epoch_path.read_text(encoding="utf-8") == initial_epoch_doc

    if clear_in_memory_taint:
        monkeypatch.setattr(oar_host_mod, "_UNCONFIRMED_COMPACTION_EPOCHS", set())

    # Explicit resume must fail before any new prompt. A fresh start uses the full baseline.
    monkeypatch.setattr(Path, "write_text", orig_write_text)
    req4 = turns.plan("oar-df-t4")
    with pytest.raises(BuiltInHostError, match="session binding is missing") as resume_exc:
        turns.run(req4, client)
    assert resume_exc.value.failure_kind == "session_missing"

    req5 = turns.plan("oar-df-t5", "start_new")
    generic_prompt_5 = render_prompt(extract_turn_authority(req5))
    turns.run(req5, client)
    assert '"mode":"delta"' not in client.sent_prompts[3]
    assert client.sent_prompts[3] == generic_prompt_5


def _start_compacting_session(turns: _Turns) -> tuple[_OfflineOarClient, Path]:
    client = _OfflineOarClient(native_session_id="oar-compacting")
    first = turns.plan("oar-first", "start_new")
    turns.run(first, client)
    binding = _session_path(turns.runtime, turn_host_lineage(first), "todo", session_file=oar_turn_session_file("codex"))
    assert binding.is_file()
    client.emit_compaction_on_turns.add(2)
    return client, binding


def test_oar_unconfirmed_compaction_revokes_native_session_binding_when_context_store_readonly(
    private_turns: _Turns, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When context-delivery is temporarily read-only (blocking epoch, taint, and cursor writes),
    revoking the real turn-sessions binding prevents a fresh process from resuming a stale delta."""
    turns, runtime = private_turns, private_turns.runtime
    client, binding_path = _start_compacting_session(turns)
    req2 = turns.plan("oar-ro-t2")
    with monkeypatch.context() as patch:
        _read_only_context(runtime, patch)
        with pytest.raises(BuiltInHostError, match="compaction observed"):
            turns.run(req2, client)
    assert not binding_path.exists()

    # Forget the in-process taint after the store becomes writable again.
    monkeypatch.setattr(oar_host_mod, "_UNCONFIRMED_COMPACTION_EPOCHS", set())

    # Turn 3 cannot resume the revoked pre-compaction binding and delivers a fresh full baseline.
    fresh_client = _OfflineOarClient(native_session_id="oar-fresh-after-revoke")
    req3 = turns.plan("oar-ro-t3")
    with pytest.raises(BuiltInHostError, match="session binding is missing") as resume_err:
        turns.run(req3, fresh_client)
    assert resume_err.value.failure_kind == "session_missing"
    req4 = turns.plan("oar-ro-t4", "start_new")
    generic_prompt_4 = render_prompt(extract_turn_authority(req4))
    turns.run(req4, fresh_client)
    assert '"mode":"delta"' not in fresh_client.sent_prompts[0]
    assert fresh_client.sent_prompts[0] == generic_prompt_4


@pytest.mark.parametrize(("replacement", "offline"), [
    pytest.param(None, False, id="same_binding"),
    pytest.param("oar-fresh-B", False, id="replaced"),
    pytest.param(None, True, id="offline"),
])
def test_oar_compaction_followed_by_timeout_revokes_only_its_own_binding(
    private_turns: _Turns, monkeypatch: pytest.MonkeyPatch, replacement: str | None, offline: bool,
) -> None:
    """After a failed rotation, a fresh process may resume a concurrent replacement only."""
    turns, runtime, project = private_turns, private_turns.runtime, private_turns.project
    client, binding_path = _start_compacting_session(turns)
    client.timeout_after_compaction_turns.add(2)
    prompt = client.prompt_stream
    saved: bytes | None = None
    storage = runtime / "context-delivery"
    original = runtime / "detached"

    def fail_rotation(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal saved
        try:
            return prompt(*args, **kwargs)
        except OarHostError:
            # Interleave a second successful start after A's compaction but before A cleans up.
            if replacement:
                fresh = turns.plan("oar-replace", "start_new")
                turns.run(fresh, _OfflineOarClient(native_session_id=replacement))
                saved = binding_path.read_bytes()
            if offline:
                storage.rename(original)
                storage.write_text("unavailable")
            else:
                _read_only_context(runtime, patch)
            raise

    req2 = turns.plan("oar-rot-t2")
    with monkeypatch.context() as patch:
        patch.setattr(client, "prompt_stream", fail_rotation)
        with pytest.raises(BuiltInHostError) as timeout_err:
            turns.run(req2, client)
    assert timeout_err.value.failure_kind == "executor_timeout"
    assert len(client.closed_session_keys) == 2
    if replacement:
        assert saved and binding_path.read_bytes() == saved
    else:
        assert not binding_path.exists()

    if offline:
        storage.unlink()
        original.rename(storage)
    req3 = turns.plan("oar-rot-t3")
    repo_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [sys.executable, "-c", (
            "from tests.control_plane.test_oar_turn_context_delivery import _probe_resume; _probe_resume()"
        )],
        input=json.dumps([req3, str(project), str(runtime), replacement]),
        cwd=str(repo_root),
        env={**os.environ, "PYTHONPATH": str(repo_root)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == (replacement or "session_missing")


def _probe_resume() -> None:

    req, project, runtime, expected = json.load(sys.stdin)

    class GuardClient(_OfflineOarClient):
        def open_session(self, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            assert expected and params.get("resume") == expected
            return super().open_session(params, **kwargs)

    client = GuardClient(native_session_id=expected or "unexpected")
    try:
        run_oar_turn_host(
            req, runtime_id="codex", runtime_root=Path(runtime), project=Path(project),
            permission_mode="read_only", oar_client=client,
        )
    except BuiltInHostError as exc:
        print(exc.failure_kind)
    else:
        assert len(client.sent_prompts) == 1
        print(expected)

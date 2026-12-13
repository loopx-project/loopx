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
from loopx.control_plane.turn_driver.oar_turn_host import run_oar_turn_host


def _fixture_module():
    path = Path(__file__).resolve().parents[2] / "examples/loopx-turn-codex-cli-e2e-smoke.py"
    spec = importlib.util.spec_from_file_location("oar_context_parity_fixture", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _OfflineOarClient:
    """Minimal offline OAR client recording exact prompt bytes and emitting optional compaction."""

    def __init__(self, *, native_session_id: str, candidate: dict[str, Any]) -> None:
        self.native_session_id = native_session_id
        self.candidate = candidate
        self.sent_prompts: list[str] = []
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
        if on_event is not None and turn_index in self.emit_compaction_on_turns:
            on_event({"kind": "context_compaction", "turn_id": params.get("turn_id")})
        if turn_index in self.timeout_after_compaction_turns:
            from loopx.hosts.oar_client import OarHostError

            raise OarHostError("executor_timeout", "simulated stream timeout after compaction", failure_kind="executor_timeout")
        return {
            "kind": "ended",
            "outcome": {"kind": "completed"},
            "native_session_id": self.native_session_id,
            "text": json.dumps(self.candidate),
        }

    def close_session(self, session_key: str = "", *_args: Any, **_kwargs: Any) -> None:
        self.closed_session_keys.append(str(session_key))


def _build_sanitized_request(
    tmp_path: Path,
    fixture: Any,
    project: Path,
    runtime: Path,
    registry: Path,
    *,
    tid: str,
    action: str,
) -> dict[str, Any]:
    code, plan = fixture._run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "turn",
            "plan",
            "--goal-id",
            fixture.GOAL_ID,
            "--agent-id",
            fixture.AGENT_ID,
            "--turn-instance-id",
            tid,
            "--host",
            "generic-cli",
            "--iteration-context",
            "fresh",
            "--execution-mode",
            "isolated-headless",
            "--include-transaction-detail",
        ]
    )
    assert code == 0, plan
    captured = prepare_turn_decision_capture(
        copy.deepcopy(plan),
        journal_path=tmp_path / tid / "journal.json",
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


def test_oar_turn_context_delivery_offline_parity_with_generic_cli(tmp_path: Path, monkeypatch):
    """Compare generic-cli vs OAR across cold, warm same-epoch delta, post-compaction re-baseline, and fallback."""
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("private capture context-read requires POSIX")
    isolate_sqlite_runtime(tmp_path, monkeypatch)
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
    candidate = {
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
    client = _OfflineOarClient(native_session_id="oar-sess-parity-01", candidate=candidate)
    client.emit_compaction_on_turns.add(2)

    # Turn 1 (cold start): OAR sends full baseline identical to generic-cli; capture records identity + digest.
    req1 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-parity-t1", action="start_new")
    generic_prompt_1 = render_prompt(extract_turn_authority(req1))
    generic_result_1 = build_host_result(req1, parse_model_json(json.dumps(candidate)), host_name="generic-cli")
    oar_result_1 = run_oar_turn_host(
        req1,
        runtime_id="codex",
        runtime_root=runtime,
        project=project,
        permission_mode="read_only",
        oar_client=client,
    )
    assert oar_result_1["result_kind"] == generic_result_1["result_kind"]
    assert oar_result_1["classification"] == generic_result_1["classification"]
    assert oar_result_1 == generic_result_1
    t1_bytes = len(client.sent_prompts[0].encode("utf-8"))
    generic_t1_bytes = len(generic_prompt_1.encode("utf-8"))
    assert t1_bytes == generic_t1_bytes

    # Verify private snapshot on disk has identity + byte digest for progressive readback.
    capture_files = [
        p for p in (runtime / "context-delivery").rglob("*.json") if p.parent.name != "oar-epochs"
    ]
    assert capture_files, "expected private context-delivery capture snapshot on disk"
    serialized_captures = [p.read_text(encoding="utf-8") for p in capture_files]
    assert any("context_digest" in raw or "sha256" in raw for raw in serialized_captures)

    # Turn 2 (same epoch, warm resume): OAR reuses confirmed baseline via delta with strictly fewer sent bytes,
    # and emits a compaction event so the persisted epoch rotates for Turn 3.
    req2 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-parity-t2", action="resume")
    generic_prompt_2 = render_prompt(extract_turn_authority(req2))
    oar_result_2 = run_oar_turn_host(
        req2,
        runtime_id="codex",
        runtime_root=runtime,
        project=project,
        permission_mode="read_only",
        oar_client=client,
    )
    assert oar_result_2["result_kind"] == "validated_progress"
    t2_prompt = client.sent_prompts[1]
    t2_bytes = len(t2_prompt.encode("utf-8"))
    generic_t2_bytes = len(generic_prompt_2.encode("utf-8"))
    assert '"mode":"delta"' in t2_prompt
    assert '"continuity_basis":"captured_file"' in t2_prompt
    assert "recovery" in t2_prompt
    assert t2_bytes < t1_bytes
    assert t2_bytes < generic_t2_bytes

    # Turn 3 (after compaction in Turn 2): persisted OAR epoch rotated -> re-establishes full baseline.
    req3 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-parity-t3", action="resume")
    generic_prompt_3 = render_prompt(extract_turn_authority(req3))
    oar_result_3 = run_oar_turn_host(
        req3,
        runtime_id="codex",
        runtime_root=runtime,
        project=project,
        permission_mode="read_only",
        oar_client=client,
    )
    assert oar_result_3["result_kind"] == "validated_progress"
    t3_prompt = client.sent_prompts[2]
    t3_bytes = len(t3_prompt.encode("utf-8"))
    assert '"mode":"delta"' not in t3_prompt
    assert t3_bytes == len(generic_prompt_3.encode("utf-8"))

    # Turn 4 (warm resume inside the new post-compaction epoch): delta resumes cleanly again.
    req4 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-parity-t4", action="resume")
    oar_result_4 = run_oar_turn_host(
        req4,
        runtime_id="codex",
        runtime_root=runtime,
        project=project,
        permission_mode="read_only",
        oar_client=client,
    )
    assert oar_result_4["result_kind"] == "validated_progress"
    assert '"mode":"delta"' in client.sent_prompts[3]
    assert len(client.sent_prompts[3].encode("utf-8")) < t3_bytes

    # Turn 5 (fallback when private capture is unavailable / permission denied): falls back cleanly to full prompt.
    monkeypatch.setattr(
        "loopx.control_plane.turn_driver.native_context_profile.private_capture_supported",
        lambda: False,
    )
    req5 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-parity-t5", action="resume")
    generic_prompt_5 = render_prompt(extract_turn_authority(req5))
    oar_result_5 = run_oar_turn_host(
        req5,
        runtime_id="codex",
        runtime_root=runtime,
        project=project,
        permission_mode="read_only",
        oar_client=client,
    )
    assert oar_result_5["result_kind"] == "validated_progress"
    assert '"mode":"delta"' not in client.sent_prompts[4]
    assert len(client.sent_prompts[4].encode("utf-8")) == len(generic_prompt_5.encode("utf-8"))

    # Turn 6 (explicit LOOPX_CONTEXT_DELIVERY=off fallback): matches generic-cli bytes exactly.
    monkeypatch.setattr(
        "loopx.control_plane.turn_driver.native_context_profile.private_capture_supported",
        lambda: True,
    )
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    req6 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-parity-t6", action="resume")
    generic_prompt_6 = render_prompt(extract_turn_authority(req6))
    run_oar_turn_host(
        req6,
        runtime_id="codex",
        runtime_root=runtime,
        project=project,
        permission_mode="read_only",
        oar_client=client,
    )
    assert '"mode":"delta"' not in client.sent_prompts[5]
    assert len(client.sent_prompts[5].encode("utf-8")) == len(generic_prompt_6.encode("utf-8"))


def test_oar_turn_host_pre_prompt_failure_preserves_error_and_closes_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-prompt resume mismatch or binding write failure must not raise UnboundLocalError or leak the OAR session."""
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    fixture = _fixture_module()
    project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=2)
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
    closed_sessions: list[str] = []
    prompt_calls = 0

    candidate = {
        "result_kind": "validated_progress",
        "classification": "seed_session",
        "summary": "Seeded OAR native session binding.",
        "recommended_action": "Continue next turn.",
        "next_action": "Resume seeded session.",
        "delivery_batch_scale": "single_surface",
        "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Seed turn.",
        "work_evidence": ["Seeded session"],
        "validation_evidence": ["Seed check"],
    }
    seed_req = _build_sanitized_request(
        tmp_path, fixture, project, runtime, registry, tid="oar-pre-fail-seed", action="start_new"
    )
    run_oar_turn_host(
        seed_req,
        runtime_id="codex",
        runtime_root=runtime,
        project=project,
        permission_mode="read_only",
        oar_client=_OfflineOarClient(native_session_id="expected-native-id", candidate=candidate),
    )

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

    req_resume = _build_sanitized_request(
        tmp_path, fixture, project, runtime, registry, tid="oar-pre-fail-1", action="resume"
    )
    with pytest.raises(BuiltInHostError) as exc_info:
        run_oar_turn_host(
            req_resume,
            runtime_id="codex",
            runtime_root=runtime,
            project=project,
            permission_mode="read_only",
            oar_client=_FakeOarClient("different-native-id"),
        )
    assert exc_info.value.failure_kind == "contract_rejected"
    assert "did not resume" in str(exc_info.value)
    assert closed_sessions == ["sess-key-1"]

    closed_sessions.clear()
    req_fresh = _build_sanitized_request(
        tmp_path, fixture, project, runtime, registry, tid="oar-pre-fail-2", action="start_new"
    )
    blocked_runtime = tmp_path / "blocked-runtime"
    blocked_runtime.write_text("not-a-directory", encoding="utf-8")
    with pytest.raises(OSError):
        run_oar_turn_host(
            req_fresh,
            runtime_id="codex",
            runtime_root=blocked_runtime,
            project=project,
            permission_mode="read_only",
            oar_client=_FakeOarClient("native-fresh-1"),
        )
    assert closed_sessions == ["sess-key-1"]
    assert prompt_calls == 0


@pytest.mark.parametrize(
    "signal_mode",
    ["stream_event", "terminal_compacted", "terminal_compaction_observed"],
)
def test_oar_compaction_epoch_write_failure_forces_full_baseline_or_fails_closed(
    signal_mode: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unwritable compaction epoch must never emit a pre-compaction delta on the resumed Turn."""
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("private capture context-read requires POSIX")
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
    from loopx.control_plane.turn_driver.oar_turn_host import _oar_epoch_state_path

    isolate_sqlite_runtime(tmp_path, monkeypatch)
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
    candidate = {
        "result_kind": "validated_progress",
        "classification": "offline_oar_compaction_fail_closed",
        "summary": "Verified compaction epoch write failure handling.",
        "recommended_action": "Continue next work item.",
        "next_action": "Proceed to next bounded step.",
        "delivery_batch_scale": "single_surface",
        "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Compaction write-failure verification turn.",
        "work_evidence": ["Verified offline artifact"],
        "validation_evidence": ["Compaction fail-closed check passed"],
    }
    monkeypatch.setattr(
        "loopx.control_plane.turn_driver.native_context_profile.private_capture_supported",
        lambda: True,
    )

    # Case 1: epoch path occupied by a directory -> write raises IsADirectoryError;
    # baseline invalidation + fail-closed epoch read guarantees Turn 3 sends full baseline.
    session_id = f"oar-sess-block-{signal_mode}"
    client = _OfflineOarClient(native_session_id=session_id, candidate=candidate)
    if signal_mode == "stream_event":
        client.emit_compaction_on_turns.add(2)
    req1 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-dir-t1", action="start_new")
    run_oar_turn_host(
        req1, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
    )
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

    client.prompt_stream = _prompt_stream_block_epoch  # type: ignore[method-assign]

    req2 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-dir-t2", action="resume")
    run_oar_turn_host(
        req2, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
    )
    assert '"mode":"delta"' in client.sent_prompts[1]

    req3 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-dir-t3", action="resume")
    generic_prompt_3 = render_prompt(extract_turn_authority(req3))
    run_oar_turn_host(
        req3, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
    )
    assert '"mode":"delta"' not in client.sent_prompts[2]
    assert len(client.sent_prompts[2].encode("utf-8")) == len(generic_prompt_3.encode("utf-8"))

    # Case 2: both epoch write AND baseline removal fail -> closes session cleanly and raises recoverable error.
    closed: list[str] = []
    orig_close = client.close_session

    def _track_close(session_key: str, **kwargs: Any) -> None:
        closed.append(session_key)
        orig_close(session_key, **kwargs)

    client.close_session = _track_close  # type: ignore[method-assign]
    if signal_mode == "stream_event":
        client.emit_compaction_on_turns.add(4)
    monkeypatch.setattr(
        "loopx.control_plane.turn_driver.oar_turn_host._invalidate_oar_context_baseline",
        lambda *_a, **_kw: False,
    )
    req4 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-dir-t4", action="resume")
    with pytest.raises(BuiltInHostError, match="compaction observed"):
        run_oar_turn_host(
            req4, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
        )
    assert closed == ["sk-oar-offline"]


@pytest.mark.parametrize("clear_in_memory_taint", [False, True], ids=["same_process", "cross_process_restart"])
def test_oar_double_invalidation_failure_with_readable_epoch_forces_full_baseline_on_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clear_in_memory_taint: bool
) -> None:
    """When both epoch write and cursor unlink fail while the old epoch remains readable, reopening forces full baseline."""
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("private capture context-read requires POSIX")
    import loopx.control_plane.turn_driver.oar_turn_host as oar_host_mod
    from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority, render_prompt
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
    from loopx.control_plane.turn_driver.oar_turn_host import (
        _oar_epoch_state_path,
        run_oar_turn_host,
    )

    isolate_sqlite_runtime(tmp_path, monkeypatch)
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
    candidate = {
        "result_kind": "validated_progress",
        "classification": "offline_oar_double_fail_reopen",
        "summary": "Verified double invalidation recovery rebuilds full baseline.",
        "recommended_action": "Continue next work item.",
        "next_action": "Proceed to next bounded step.",
        "delivery_batch_scale": "single_surface",
        "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Double-failure reopen verification turn.",
        "work_evidence": ["Verified offline artifact"],
        "validation_evidence": ["Double-failure reopen check passed"],
    }
    monkeypatch.setattr(
        "loopx.control_plane.turn_driver.native_context_profile.private_capture_supported",
        lambda: True,
    )
    session_id = "oar-double-fail-readable-epoch"
    client = _OfflineOarClient(native_session_id=session_id, candidate=candidate)

    # Turn 1: normal compaction creates a real readable 0o600 epoch marker on disk.
    client.emit_compaction_on_turns.add(1)
    req1 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-df-t1", action="start_new")
    run_oar_turn_host(
        req1, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
    )
    epoch_path = _oar_epoch_state_path(runtime, "codex", session_id)
    assert epoch_path.is_file()
    initial_epoch_doc = epoch_path.read_text(encoding="utf-8")

    # Turn 2: full baseline persisted against the readable epoch marker.
    req2 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-df-t2", action="resume")
    run_oar_turn_host(
        req2, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
    )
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

    req3 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-df-t3", action="resume")
    with pytest.raises(BuiltInHostError, match="compaction observed") as exc_info:
        run_oar_turn_host(
            req3, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
        )
    assert exc_info.value.native_session_sha256 is None
    assert '"mode":"delta"' in client.sent_prompts[2]
    # Old epoch marker is STILL readable on disk with its original content!
    assert epoch_path.read_text(encoding="utf-8") == initial_epoch_doc

    if clear_in_memory_taint:
        with oar_host_mod._UNCONFIRMED_COMPACTION_LOCK:
            oar_host_mod._UNCONFIRMED_COMPACTION_EPOCHS.clear()

    # Turn 4: because unconfirmed compaction revoked the persisted binding, resume MUST fail closed
    # with session_missing, and a fresh iteration (start_new) delivers a full baseline (never stale delta).
    monkeypatch.setattr(Path, "write_text", orig_write_text)
    req4 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-df-t4", action="resume")
    with pytest.raises(BuiltInHostError, match="session binding is missing") as resume_exc:
        run_oar_turn_host(
            req4, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
        )
    assert resume_exc.value.failure_kind == "session_missing"

    req5 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-df-t5", action="start_new")
    generic_prompt_5 = render_prompt(extract_turn_authority(req5))
    run_oar_turn_host(
        req5, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
    )
    assert '"mode":"delta"' not in client.sent_prompts[3]
    assert len(client.sent_prompts[3].encode("utf-8")) == len(generic_prompt_5.encode("utf-8"))


def test_oar_unconfirmed_compaction_revokes_native_session_binding_when_context_store_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When context-delivery is temporarily read-only (blocking epoch, taint, and cursor writes),
    revoking the real turn-sessions binding prevents a fresh process from resuming a stale delta."""
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("private capture context-read requires POSIX")
    from loopx.control_plane.turn_driver import oar_turn_host as oar_host_mod
    from loopx.control_plane.turn_driver.codex_sessions import _session_path
    from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority, render_prompt
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
    from loopx.control_plane.turn_driver.oar_turn_host import (
        oar_turn_session_file,
        run_oar_turn_host,
    )
    from loopx.control_plane.quota.turn_envelope import turn_host_lineage

    isolate_sqlite_runtime(tmp_path, monkeypatch)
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
    candidate = {
        "result_kind": "validated_progress",
        "classification": "offline_oar_readonly_context_store",
        "summary": "OAR progress under read-only context-delivery recovery.",
        "recommended_action": "Continue next work item.",
        "next_action": "Proceed to next bounded step.",
        "delivery_batch_scale": "single_surface",
        "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Read-only context-delivery recovery verification.",
        "work_evidence": ["verified"],
        "validation_evidence": ["checked"],
    }
    monkeypatch.setattr(
        "loopx.control_plane.turn_driver.native_context_profile.private_capture_supported",
        lambda: True,
    )
    session_id = "oar-readonly-ctx-store"
    client = _OfflineOarClient(native_session_id=session_id, candidate=candidate)

    req1 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-ro-t1", action="start_new")
    run_oar_turn_host(
        req1, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
    )
    lineage = turn_host_lineage(req1)
    binding_path = _session_path(runtime, lineage, "todo", session_file=oar_turn_session_file("codex"))
    assert binding_path.is_file()

    # Turn 2 observes compaction while the entire context-delivery tree rejects writes/unlinks.
    client.emit_compaction_on_turns.add(2)
    context_root = (runtime / "context-delivery").resolve()
    orig_write_text = Path.write_text
    orig_unlink = Path.unlink

    def _ro_write(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
        if context_root in self.resolve(strict=False).parents or self.resolve(strict=False) == context_root:
            raise PermissionError("simulated read-only context-delivery store")
        return orig_write_text(self, data, *args, **kwargs)

    def _ro_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if context_root in self.resolve(strict=False).parents:
            raise PermissionError("simulated read-only context-delivery store")
        return orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", _ro_write)
    monkeypatch.setattr(Path, "unlink", _ro_unlink)
    req2 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-ro-t2", action="resume")
    with pytest.raises(BuiltInHostError, match="compaction observed"):
        run_oar_turn_host(
            req2, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
        )
    # The real persisted session binding in turn-sessions/ MUST have been revoked.
    assert not binding_path.exists()

    # Simulate a brand-new host process (no in-memory taint, context-delivery writable again).
    monkeypatch.setattr(Path, "write_text", orig_write_text)
    monkeypatch.setattr(Path, "unlink", orig_unlink)
    with oar_host_mod._UNCONFIRMED_COMPACTION_LOCK:
        oar_host_mod._UNCONFIRMED_COMPACTION_EPOCHS.clear()

    # Turn 3 cannot resume the revoked pre-compaction binding and delivers a fresh full baseline.
    fresh_client = _OfflineOarClient(native_session_id="oar-fresh-after-revoke", candidate=candidate)
    req3 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-ro-t3", action="resume")
    with pytest.raises(BuiltInHostError, match="session binding is missing") as resume_err:
        run_oar_turn_host(
            req3, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=fresh_client
        )
    assert resume_err.value.failure_kind == "session_missing"
    req4 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-ro-t4", action="start_new")
    generic_prompt_4 = render_prompt(extract_turn_authority(req4))
    run_oar_turn_host(
        req4, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=fresh_client
    )
    assert '"mode":"delta"' not in fresh_client.sent_prompts[0]
    assert len(fresh_client.sent_prompts[0].encode("utf-8")) == len(generic_prompt_4.encode("utf-8"))


@pytest.mark.parametrize("replacement", [None, "oar-fresh-B"], ids=["same_binding", "replaced"])
def test_oar_compaction_followed_by_timeout_revokes_only_its_own_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replacement: str | None,
) -> None:
    """After a failed rotation, a fresh process may resume a concurrent replacement only."""
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("private capture context-read requires POSIX")
    import subprocess
    import sys
    from loopx.control_plane.turn_driver.codex_sessions import _session_path
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
    from loopx.control_plane.turn_driver.oar_turn_host import (
        oar_turn_session_file,
        run_oar_turn_host,
    )
    from loopx.control_plane.quota.turn_envelope import turn_host_lineage

    isolate_sqlite_runtime(tmp_path, monkeypatch)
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
    candidate = {
        "result_kind": "validated_progress",
        "classification": "offline_oar_timeout_after_compaction",
        "summary": "OAR timeout after compaction under read-only context-delivery.",
        "recommended_action": "Continue next work item.",
        "next_action": "Proceed to next bounded step.",
        "delivery_batch_scale": "single_surface",
        "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Read-only timeout compaction verification.",
        "work_evidence": ["verified"],
        "validation_evidence": ["checked"],
    }
    monkeypatch.setattr(
        "loopx.control_plane.turn_driver.native_context_profile.private_capture_supported",
        lambda: True,
    )
    session_id = "oar-ro-timeout-session"
    client = _OfflineOarClient(native_session_id=session_id, candidate=candidate)

    req1 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-rot-t1", action="start_new")
    run_oar_turn_host(
        req1, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
    )
    lineage = turn_host_lineage(req1)
    binding_path = _session_path(runtime, lineage, "todo", session_file=oar_turn_session_file("codex"))
    assert binding_path.is_file()

    # Turn 2 emits context_compaction then times out while context-delivery rejects writes/unlinks.
    client.emit_compaction_on_turns.add(2)
    client.timeout_after_compaction_turns.add(2)
    context_root = (runtime / "context-delivery").resolve()
    orig_write_text = Path.write_text
    orig_unlink = Path.unlink

    def _ro_write(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
        if context_root in self.resolve(strict=False).parents or self.resolve(strict=False) == context_root:
            raise PermissionError("simulated read-only context-delivery store")
        return orig_write_text(self, data, *args, **kwargs)

    def _ro_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if context_root in self.resolve(strict=False).parents:
            raise PermissionError("simulated read-only context-delivery store")
        return orig_unlink(self, *args, **kwargs)

    from loopx.hosts.oar_client import OarHostError

    prompt = client.prompt_stream
    saved: bytes | None = None

    def fail_rotation(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal saved
        try:
            return prompt(*args, **kwargs)
        except OarHostError:
            # Interleave a second successful start after A's compaction but before A cleans up.
            if replacement:
                fresh = _build_sanitized_request(
                    tmp_path, fixture, project, runtime, registry, tid="oar-replace", action="start_new"
                )
                run_oar_turn_host(
                    fresh, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only",
                    oar_client=_OfflineOarClient(native_session_id=replacement, candidate=candidate),
                )
                saved = binding_path.read_bytes()
            monkeypatch.setattr(Path, "write_text", _ro_write)
            monkeypatch.setattr(Path, "unlink", _ro_unlink)
            raise

    monkeypatch.setattr(client, "prompt_stream", fail_rotation)
    req2 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-rot-t2", action="resume")
    with pytest.raises(BuiltInHostError) as timeout_err:
        run_oar_turn_host(
            req2, runtime_id="codex", runtime_root=runtime, project=project, permission_mode="read_only", oar_client=client
        )
    assert timeout_err.value.failure_kind == "executor_timeout"
    assert len(client.closed_session_keys) == 2
    if replacement:
        assert saved and binding_path.read_bytes() == saved
    else:
        assert not binding_path.exists()

    monkeypatch.setattr(Path, "write_text", orig_write_text)
    monkeypatch.setattr(Path, "unlink", orig_unlink)
    req3 = _build_sanitized_request(tmp_path, fixture, project, runtime, registry, tid="oar-rot-t3", action="resume")
    repo_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [sys.executable, "-c", (
            "from tests.control_plane.test_oar_turn_context_delivery import _probe_resume; _probe_resume()"
        )],
        input=json.dumps([req3, str(project), str(runtime), replacement, candidate]),
        cwd=str(repo_root),
        env={**os.environ, "PYTHONPATH": str(repo_root)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == (replacement or "session_missing")


def _probe_resume() -> None:
    import sys
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
    from loopx.control_plane.turn_driver.oar_turn_host import run_oar_turn_host

    req, project, runtime, expected, candidate = json.load(sys.stdin)

    class GuardClient(_OfflineOarClient):
        def open_session(self, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            assert expected and params.get("resume") == expected
            return super().open_session(params, **kwargs)

    client = GuardClient(native_session_id=expected or "unexpected", candidate=candidate)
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

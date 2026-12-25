"""Unit tests for hookless codex_app_ssh_goal turn-bound Inbox capture (loopx#12424)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import loopx.control_plane.quota.execution_preparation as exec_prep
import loopx.control_plane.quota.settlement as settlement_mod
import loopx.control_plane.turn_driver.codex_context as codex_ctx
import loopx.thread_agent_binding as tab


def test_codex_ssh_goal_inbox_turn_capture_enables_native_inbox_read_scope_fail_closed(
    tmp_path: Path, monkeypatch,
) -> None:
    session_id = "00000000-0000-7000-8000-000000012424"
    goal_id = "goal-ssh-12424"
    agent_id = "peer-ssh"
    todo_id = "todo_" + "a" * 24
    turn_id = "guided-start:11223344556677889900aabbccddeeff"
    event_id = "evt-12424"
    registry_path = tmp_path / "registry.json"
    registry_path.write_text("{}", encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    context_root = runtime_root / "context-delivery"
    context_root.mkdir(parents=True, mode=0o700)
    os.chmod(context_root, 0o700)

    guard_payload = {
        "ok": True,
        "registry": str(registry_path),
        "runtime_root": str(runtime_root),
        "goal_id": goal_id,
        "normal_delivery_allowed": True,
        "execution_preparation": {
            "agent_id": agent_id,
            "todo_id": todo_id,
            "state": "ready",
        },
        "heartbeat_receipt": {
            "turn_instance_id": turn_id,
            "event_id": event_id,
            "native_inbox_directory_bound": True,
        },
    }
    capture_path = tmp_path / "delivery.json"
    raw = json.dumps(guard_payload, sort_keys=True).encode("utf-8")
    capture_path.write_bytes(raw)
    os.chmod(capture_path, 0o600)
    capture_sha = hashlib.sha256(raw).hexdigest()

    monkeypatch.setenv("CODEX_THREAD_ID", session_id)
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    session_dir = codex_ctx.codex_context_directory(root=str(context_root), session=session_id, create=True)
    assert session_dir is not None
    session_path = Path(session_dir)

    # 1. Fail-closed negative: unbound thread writes nothing and resolves to None.
    monkeypatch.setattr(
        tab,
        "resolve_registry_thread_agent_binding",
        lambda **_kw: {"status": "missing", "goal_id": None, "agent_id": None},
    )
    codex_ctx.record_codex_inbox_turn_capture(
        guard_payload, capture_path=capture_path, capture_sha256=capture_sha, directory=session_dir,
    )
    assert not (session_path / "codex-inbox-turn.json").exists()
    assert not (session_path / "state.json").exists()

    # 2. Positive: bound hookless codex_app_ssh_goal thread writes codex-inbox-turn.json without creating state.json.
    monkeypatch.setattr(
        tab,
        "resolve_registry_thread_agent_binding",
        lambda **_kw: {"status": "bound", "goal_id": goal_id, "agent_id": agent_id},
    )
    codex_ctx.record_codex_inbox_turn_capture(
        guard_payload, capture_path=capture_path, capture_sha256=capture_sha, directory=session_dir,
    )
    assert (session_path / "codex-inbox-turn.json").is_file()
    assert not (session_path / "state.json").exists()

    monkeypatch.setattr(
        settlement_mod,
        "read_heartbeat_settlement",
        lambda *_a, **_kw: SimpleNamespace(
            progress={"state": "writeback_required"},
            heartbeat_receipt={"event_id": event_id},
            native_inbox_directory_matches=True,
            prepared_lease_required=True,
            prepared_lease={"expected_version": 1},
        ),
    )
    monkeypatch.setattr(exec_prep, "active_task_lease_matches_prepared_receipt", lambda **_kw: True)

    scope = codex_ctx.native_inbox_read_scope(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        requested_turn_id=turn_id,
        context_root=str(context_root),
    )
    assert scope == codex_ctx.NativeInboxReadScope(turn_instance_id=turn_id)

    # 3. Fail-closed negatives: mismatched turn_id, wrong agent_id, or tampered capture file all return None.
    assert codex_ctx.native_inbox_read_scope(
        registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id, agent_id=agent_id,
        requested_turn_id="guided-start:other", context_root=str(context_root),
    ) is None
    assert codex_ctx.native_inbox_read_scope(
        registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id, agent_id="other-agent",
        requested_turn_id=turn_id, context_root=str(context_root),
    ) is None
    capture_path.write_bytes(raw + b" ")
    assert codex_ctx.native_inbox_read_scope(
        registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id, agent_id=agent_id,
        requested_turn_id=turn_id, context_root=str(context_root),
    ) is None

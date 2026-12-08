"""End-to-end tests for native PreCompact -> PostCompact -> SessionStart(compact) fold handoff."""
from __future__ import annotations

from pathlib import Path

from loopx.control_plane.turn_driver import codex_context


def _seed_session_with_verified_fold(
    tmp_path: Path,
    *,
    with_recovery: bool = False,
    with_candidate: bool = True,
) -> Path:
    ctx_dir = tmp_path / "ctx"
    ctx_dir.mkdir(parents=True, exist_ok=True)
    ctx_dir.chmod(0o700)
    codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "sess-real-compact",
            "cwd": str(tmp_path),
            "hook_event_name": "SessionStart",
            "source": "startup",
        },
    )
    state = codex_context._state(ctx_dir)
    epoch = state["context_epoch"]
    if with_candidate:
        state["candidate"] = {"basis": "native_hook_assumption", "capture_bytes_verified": True}
    if with_recovery:
        state["recovery"] = {
            "command": "loopx quota context-read --reference-file /tmp/ref.json --offset 0",
            "sha256": "a" * 64,
            "total_bytes": 128,
            "target": {"context_epoch": epoch},
        }
    state["semantic_unit_folds"] = {
        f"todo_1:turn_1:cqr_1:{epoch}": {
            "operator": "FoldToReceipt",
            "todo_id": "todo_1",
            "turn_instance_id": "turn_1",
            "completion_receipt_id": "cqr_1",
            "replacement_text": "Verified Todo 1 fold receipt: PR #10657 tests passed (14/14 TS, 83/83 Py).",
            "preserved_failure_facts": ["base-census-10650"],
            "preserved_open_obligations": ["await-gpt-approve"],
        }
    }
    codex_context._save(ctx_dir, state)
    return ctx_dir


def test_real_host_precompact_postcompact_sessionstart_compact_delivers_fold_once(tmp_path: Path) -> None:
    ctx_dir = _seed_session_with_verified_fold(tmp_path, with_recovery=True, with_candidate=True)

    # Real host hooks carry NO event["semantic_unit_fold"] payload.
    pre_out = codex_context.codex_context_hook(
        str(ctx_dir),
        {"session_id": "sess-real-compact", "cwd": str(tmp_path), "hook_event_name": "PreCompact"},
    )
    assert pre_out == {}
    after_pre = codex_context._state(ctx_dir)
    assert "semantic_unit_folds" not in after_pre
    assert after_pre["compaction_fold_handoff"]["delivered"] is False
    assert after_pre["compaction_fold_handoff"]["fold_count"] == 1

    post_out = codex_context.codex_context_hook(
        str(ctx_dir),
        {"session_id": "sess-real-compact", "cwd": str(tmp_path), "hook_event_name": "PostCompact"},
    )
    assert post_out == {}
    assert codex_context._state(ctx_dir)["compaction_fold_handoff"]["delivered"] is False

    # SessionStart(source="compact") merges verified fold replacement text onto recovery additionalContext!
    start_out = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "sess-real-compact",
            "cwd": str(tmp_path),
            "hook_event_name": "SessionStart",
            "source": "compact",
        },
    )
    hook_out = start_out["hookSpecificOutput"]
    assert hook_out["hookEventName"] == "SessionStart"
    assert "LoopX model-context baseline invalidated." in hook_out["additionalContext"]
    assert "Verified Todo 1 fold receipt: PR #10657 tests passed" in hook_out["additionalContext"]
    handoff_meta = hook_out["semanticUnitCompactionHandoff"]
    assert handoff_meta["schema_version"] == "native_compaction_fold_handoff_v0"
    assert handoff_meta["fold_count"] == 1
    assert codex_context._state(ctx_dir)["compaction_fold_handoff"]["delivered"] is True

    # Replay of SessionStart(source="compact") does NOT re-inject the already-delivered fold handoff.
    replay_out = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "sess-real-compact",
            "cwd": str(tmp_path),
            "hook_event_name": "SessionStart",
            "source": "compact",
        },
    )
    replay_hook = replay_out["hookSpecificOutput"]
    assert "semanticUnitCompactionHandoff" not in replay_hook
    assert "Verified Todo 1 fold receipt" not in replay_hook["additionalContext"]

    # Fresh startup clears stale compaction handoff fail-closed.
    codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "sess-real-compact",
            "cwd": str(tmp_path),
            "hook_event_name": "SessionStart",
            "source": "startup",
        },
    )
    assert "compaction_fold_handoff" not in codex_context._state(ctx_dir)


def test_real_host_compaction_delivers_standalone_fold_handoff_without_recovery(tmp_path: Path) -> None:
    ctx_dir = _seed_session_with_verified_fold(tmp_path, with_recovery=False, with_candidate=False)

    codex_context.codex_context_hook(
        str(ctx_dir),
        {"session_id": "sess-real-compact", "cwd": str(tmp_path), "hook_event_name": "PreCompact"},
    )
    start_out = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "sess-real-compact",
            "cwd": str(tmp_path),
            "hook_event_name": "SessionStart",
            "source": "compact",
        },
    )
    hook_out = start_out["hookSpecificOutput"]
    assert hook_out["hookEventName"] == "SessionStart"
    assert "Verified Todo 1 fold receipt" in hook_out["additionalContext"]
    assert hook_out["semanticUnitCompactionHandoff"]["fold_count"] == 1

    # Repeated SessionStart(compact) without recovery returns empty dict once delivered.
    repeat_out = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "sess-real-compact",
            "cwd": str(tmp_path),
            "hook_event_name": "SessionStart",
            "source": "compact",
        },
    )
    assert repeat_out == {}


def test_default_off_session_without_folds_emits_no_compaction_handoff(tmp_path: Path) -> None:
    ctx_dir = tmp_path / "ctx-empty"
    ctx_dir.mkdir(parents=True, exist_ok=True)
    ctx_dir.chmod(0o700)
    codex_context.codex_context_hook(
        str(ctx_dir),
        {"session_id": "sess-empty", "cwd": str(tmp_path), "hook_event_name": "SessionStart", "source": "startup"},
    )
    codex_context.codex_context_hook(
        str(ctx_dir),
        {"session_id": "sess-empty", "cwd": str(tmp_path), "hook_event_name": "PreCompact"},
    )
    out = codex_context.codex_context_hook(
        str(ctx_dir),
        {"session_id": "sess-empty", "cwd": str(tmp_path), "hook_event_name": "SessionStart", "source": "compact"},
    )
    assert out == {}
    assert "compaction_fold_handoff" not in codex_context._state(ctx_dir)

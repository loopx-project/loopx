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


def test_same_epoch_multi_round_compaction_never_reemits_earlier_delivered_folds(tmp_path: Path) -> None:
    """Three+ consecutive same-epoch compactions emit A, then B, then nothing, then C (never A -> B -> A)."""
    ctx_dir = _seed_session_with_verified_fold(tmp_path, with_recovery=False, with_candidate=False)
    epoch = codex_context._state(ctx_dir)["context_epoch"]

    def _run_compaction_cycle() -> dict[str, object]:
        assert (
            codex_context.codex_context_hook(
                str(ctx_dir),
                {"session_id": "sess-real-compact", "cwd": str(tmp_path), "hook_event_name": "PreCompact"},
            )
            == {}
        )
        assert (
            codex_context.codex_context_hook(
                str(ctx_dir),
                {"session_id": "sess-real-compact", "cwd": str(tmp_path), "hook_event_name": "PostCompact"},
            )
            == {}
        )
        return codex_context.codex_context_hook(
            str(ctx_dir),
            {
                "session_id": "sess-real-compact",
                "cwd": str(tmp_path),
                "hook_event_name": "SessionStart",
                "source": "compact",
            },
        )

    # Round 1: delivers Todo 1 (A).
    r1 = _run_compaction_cycle()
    assert codex_context._state(ctx_dir)["context_epoch"] == epoch
    r1_out = r1["hookSpecificOutput"]
    assert "Verified Todo 1 fold receipt" in r1_out["additionalContext"]
    assert [f["todo_id"] for f in r1_out["semanticUnitCompactionHandoff"]["folds"]] == ["todo_1"]

    # Round 2: add Todo 2 (B) in the same epoch -> delivers ONLY B.
    state = codex_context._state(ctx_dir)
    state["semantic_unit_folds"][f"todo_2:turn_2:cqr_2:{epoch}"] = {
        "operator": "FoldToReceipt",
        "todo_id": "todo_2",
        "turn_instance_id": "turn_2",
        "completion_receipt_id": "cqr_2",
        "replacement_text": "Verified Todo 2 fold receipt: PR #10659 multi-round check.",
    }
    codex_context._save(ctx_dir, state)
    r2 = _run_compaction_cycle()
    assert codex_context._state(ctx_dir)["context_epoch"] == epoch
    r2_out = r2["hookSpecificOutput"]
    assert "Verified Todo 2 fold receipt" in r2_out["additionalContext"]
    assert "Verified Todo 1 fold receipt" not in r2_out["additionalContext"]
    assert [f["todo_id"] for f in r2_out["semanticUnitCompactionHandoff"]["folds"]] == ["todo_2"]

    # Round 3: no new folds -> must emit NOTHING (never re-emit A).
    r3 = _run_compaction_cycle()
    assert codex_context._state(ctx_dir)["context_epoch"] == epoch
    assert r3 == {}

    # Round 4: add Todo 3 (C) -> delivers ONLY C (neither A nor B).
    state = codex_context._state(ctx_dir)
    state["semantic_unit_folds"][f"todo_3:turn_3:cqr_3:{epoch}"] = {
        "operator": "FoldToReceipt",
        "todo_id": "todo_3",
        "turn_instance_id": "turn_3",
        "completion_receipt_id": "cqr_3",
        "replacement_text": "Verified Todo 3 fold receipt: bounded delivery preserved.",
    }
    codex_context._save(ctx_dir, state)
    r4 = _run_compaction_cycle()
    assert codex_context._state(ctx_dir)["context_epoch"] == epoch
    r4_out = r4["hookSpecificOutput"]
    assert "Verified Todo 3 fold receipt" in r4_out["additionalContext"]
    assert "Verified Todo 1 fold receipt" not in r4_out["additionalContext"]
    assert "Verified Todo 2 fold receipt" not in r4_out["additionalContext"]
    assert [f["todo_id"] for f in r4_out["semanticUnitCompactionHandoff"]["folds"]] == ["todo_3"]

    # Round 5: no new folds again -> emits NOTHING.
    assert _run_compaction_cycle() == {}


def test_long_lived_same_epoch_compaction_never_reemits_after_67_deliveries(tmp_path: Path) -> None:
    """Long-lived same-epoch sessions keep delivered identity aligned with live folds past 64+ rounds."""
    ctx_dir = tmp_path / "ctx-long"
    ctx_dir.mkdir(parents=True, exist_ok=True)
    ctx_dir.chmod(0o700)
    codex_context.codex_context_hook(
        str(ctx_dir),
        {"session_id": "sess-long-real", "cwd": str(tmp_path), "hook_event_name": "SessionStart", "source": "startup"},
    )
    epoch = codex_context._state(ctx_dir)["context_epoch"]

    for i in range(1, 68):
        state = codex_context._state(ctx_dir)
        folds = dict(state.get("semantic_unit_folds") or {})
        folds[f"todo_{i}:turn_{i}:cqr_{i}:{epoch}"] = {
            "operator": "FoldToReceipt",
            "todo_id": f"todo_{i}",
            "turn_instance_id": f"turn_{i}",
            "completion_receipt_id": f"cqr_{i}",
            "replacement_text": f"Verified Todo {i} fold receipt.",
        }
        state["semantic_unit_folds"] = folds
        codex_context._save(ctx_dir, state)

        assert (
            codex_context.codex_context_hook(
                str(ctx_dir),
                {"session_id": "sess-long-real", "cwd": str(tmp_path), "hook_event_name": "PreCompact"},
            )
            == {}
        )
        out = codex_context.codex_context_hook(
            str(ctx_dir),
            {
                "session_id": "sess-long-real",
                "cwd": str(tmp_path),
                "hook_event_name": "SessionStart",
                "source": "compact",
            },
        )
        handoff = out["hookSpecificOutput"]["semanticUnitCompactionHandoff"]
        assert [f["todo_id"] for f in handoff["folds"]] == [f"todo_{i}"]

    # 68th compaction with no new folds must emit nothing (never re-emit todo_1).
    assert (
        codex_context.codex_context_hook(
            str(ctx_dir),
            {"session_id": "sess-long-real", "cwd": str(tmp_path), "hook_event_name": "PreCompact"},
        )
        == {}
    )
    assert (
        codex_context.codex_context_hook(
            str(ctx_dir),
            {
                "session_id": "sess-long-real",
                "cwd": str(tmp_path),
                "hook_event_name": "SessionStart",
                "source": "compact",
            },
        )
        == {}
    )


def test_session_start_compact_with_semantic_unit_anchor_still_delivers_compaction_handoff_once(
    tmp_path: Path,
) -> None:
    """SessionStart(compact) carrying a semantic_unit_anchor must still deliver the compaction fold handoff once."""
    ctx_dir = tmp_path / "ctx-anchor-handoff"
    ctx_dir.mkdir(parents=True, exist_ok=True)
    ctx_dir.chmod(0o700)
    codex_context._save(
        ctx_dir,
        {
            "session_id": "sess-anchor",
            "cwd": str(tmp_path),
            "context_epoch": "ep-1",
            "candidate": {"capture_bytes_verified": True},
            "semantic_unit_folds": {
                "todo_prev:turn_1:cqr_1:ep-1": {
                    "operator": "FoldToReceipt",
                    "todo_id": "todo_prev",
                    "turn_instance_id": "turn_1",
                    "completion_receipt_id": "cqr_1",
                    "replacement_text": "Verified prior Todo fold summary across compaction.",
                }
            },
        },
    )
    assert (
        codex_context.codex_context_hook(
            str(ctx_dir),
            {"session_id": "sess-anchor", "cwd": str(tmp_path), "hook_event_name": "PreCompact"},
        )
        == {}
    )
    ep2 = codex_context._state(ctx_dir)["context_epoch"]
    assert ep2 != "ep-1"

    # SessionStart(compact) also carries a semantic_unit_anchor for the next Todo.
    anchor_event = {
        "session_id": "sess-anchor",
        "cwd": str(tmp_path),
        "hook_event_name": "SessionStart",
        "source": "compact",
        "semantic_unit_anchor": {
            "todo_id": "todo_next",
            "turn_instance_id": "turn_2",
            "anchor_step_index": 0,
            "prefix_digest": "a" * 64,
        },
    }
    first = codex_context.codex_context_hook(str(ctx_dir), anchor_event)
    hook_out = first["hookSpecificOutput"]
    assert hook_out["semanticUnitAnchor"]["todo_id"] == "todo_next"
    assert hook_out["semanticUnitCompactionHandoff"]["fold_count"] == 1
    assert [f["todo_id"] for f in hook_out["semanticUnitCompactionHandoff"]["folds"]] == ["todo_prev"]
    assert "Verified prior Todo fold summary across compaction." in hook_out["additionalContext"]
    assert codex_context._state(ctx_dir)["compaction_fold_handoff"]["delivered"] is True

    # Replaying the exact same SessionStart(compact) with semantic_unit_anchor must NOT re-emit the handoff.
    replay = codex_context.codex_context_hook(str(ctx_dir), anchor_event)
    replay_out = replay["hookSpecificOutput"]
    assert replay_out["semanticUnitAnchor"]["todo_id"] == "todo_next"
    assert "semanticUnitCompactionHandoff" not in replay_out
    assert "Verified prior Todo fold summary across compaction." not in replay_out.get("additionalContext", "")


def test_precompact_fold_added_before_session_start_is_included_in_compaction_handoff(
    tmp_path: Path,
) -> None:
    """A fold recorded after PreCompact creates an undelivered handoff is merged on SessionStart(compact)."""
    ctx_dir = tmp_path / "ctx-merge-handoff"
    ctx_dir.mkdir(parents=True, exist_ok=True)
    ctx_dir.chmod(0o700)
    codex_context.codex_context_hook(
        str(ctx_dir),
        {"session_id": "sess-merge", "cwd": str(tmp_path), "hook_event_name": "SessionStart", "source": "startup"},
    )
    epoch = codex_context._state(ctx_dir)["context_epoch"]
    state = codex_context._state(ctx_dir)
    state["semantic_unit_folds"] = {
        f"todo_1:t1:c1:{epoch}": {
            "operator": "FoldToReceipt",
            "todo_id": "todo_1",
            "turn_instance_id": "t1",
            "completion_receipt_id": "c1",
            "replacement_text": "Verified Todo 1 before PreCompact.",
        }
    }
    codex_context._save(ctx_dir, state)

    assert (
        codex_context.codex_context_hook(
            str(ctx_dir),
            {"session_id": "sess-merge", "cwd": str(tmp_path), "hook_event_name": "PreCompact"},
        )
        == {}
    )
    # Add todo_2 while compaction_fold_handoff is still undelivered.
    state = codex_context._state(ctx_dir)
    state["semantic_unit_folds"][f"todo_2:t2:c2:{epoch}"] = {
        "operator": "FoldToReceipt",
        "todo_id": "todo_2",
        "turn_instance_id": "t2",
        "completion_receipt_id": "c2",
        "replacement_text": "Verified Todo 2 added before SessionStart.",
    }
    codex_context._save(ctx_dir, state)

    out = codex_context.codex_context_hook(
        str(ctx_dir),
        {
            "session_id": "sess-merge",
            "cwd": str(tmp_path),
            "hook_event_name": "SessionStart",
            "source": "compact",
        },
    )
    hook_out = out["hookSpecificOutput"]
    assert [f["todo_id"] for f in hook_out["semanticUnitCompactionHandoff"]["folds"]] == ["todo_1", "todo_2"]
    assert "Verified Todo 1 before PreCompact." in hook_out["additionalContext"]
    assert "Verified Todo 2 added before SessionStart." in hook_out["additionalContext"]

    # Subsequent compaction with no new folds must emit nothing.
    assert (
        codex_context.codex_context_hook(
            str(ctx_dir),
            {"session_id": "sess-merge", "cwd": str(tmp_path), "hook_event_name": "PreCompact"},
        )
        == {}
    )
    assert (
        codex_context.codex_context_hook(
            str(ctx_dir),
            {
                "session_id": "sess-merge",
                "cwd": str(tmp_path),
                "hook_event_name": "SessionStart",
                "source": "compact",
            },
        )
        == {}
    )

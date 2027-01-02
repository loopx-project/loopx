"""End-to-end tests for native PreCompact -> PostCompact -> SessionStart(compact) fold handoff."""
from __future__ import annotations

import json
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


def test_bounded_compaction_exposes_each_retained_obligation(tmp_path: Path) -> None:
    for rotate in (False, True):
        root = tmp_path / str(rotate)
        ctx = _seed_session_with_verified_fold(root, with_candidate=rotate)
        state = codex_context._state(ctx)
        state["semantic_unit_folds"] = {
            f"k{i}": {
                "operator": "FoldToReceipt",
                "todo_id": f"todo_{i}",
                "completion_receipt_id": f"cqr_{i}",
                "turn_instance_id": f"turn_{i}",
                "replacement_text": f"UNIT_{i} " + "x" * 1800 + f'\nopen_obligations: ["wait-{i}"]',
                "preserved_open_obligations": [f"wait-{i}"],
                "preserved_failure_facts": [f"failure-{i}"],
            }
            for i in range(6)
        }
        codex_context._save(ctx, state)
        event = {"session_id": "sess-real-compact", "cwd": str(root)}
        for name in ("PreCompact", "PostCompact"):
            codex_context.codex_context_hook(str(ctx), dict(event, hook_event_name=name))
        start = dict(event, hook_event_name="SessionStart", source="compact")
        out = codex_context.codex_context_hook(str(ctx), start)["hookSpecificOutput"]
        folds = out["semanticUnitCompactionHandoff"]["folds"]
        assert [row["todo_id"] for row in folds] == [f"todo_{i}" for i in range(2, 6)]
        text = out["additionalContext"]
        assert all(f"wait-{i}" in text for i in range(2, 6))
        assert all(f"failure-{i}" in text for i in range(2, 6))
        assert "2 earlier receipts omitted" in text
        assert len(codex_context._state(ctx)["compaction_fold_handoff"]["additional_context"]) <= 4096
        replay = codex_context.codex_context_hook(str(ctx), start)
        assert "semanticUnitCompactionHandoff" not in replay.get("hookSpecificOutput", {})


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


def test_reset_preserves_whole_facts_or_the_original_omission_count(tmp_path: Path) -> None:
    for count, size in ((1, 300), (17, 12), (64, 128)):
        root = tmp_path / str(count)
        ctx = _seed_session_with_verified_fold(root)
        event = {"session_id": "sess-real-compact", "cwd": str(root)}
        state = codex_context._state(ctx)
        first = next(iter(state["semantic_unit_folds"].values()))
        facts = [f"review-{i}-" + "x" * size + "-end" for i in range(count)]
        first["preserved_open_obligations"] = facts
        first["replacement_text"] = "r" * 1700 + "\nopen_obligations: " + json.dumps(facts)
        codex_context._save(ctx, state)
        codex_context.codex_context_hook(str(ctx), dict(event, hook_event_name="PreCompact"))
        # Re-render a retained receipt under a smaller share after an interrupted read.
        state = codex_context._state(ctx)
        state["pending"] = {"ranges": {}}
        state["semantic_unit_folds"] = {
            f"next-{i}": {"operator": "FoldToReceipt", "replacement_text": "n" * 1700}
            for i in range(3)
        }
        codex_context._save(ctx, state)
        codex_context.codex_context_hook(str(ctx), dict(event, hook_event_name="Interrupt"))
        start = dict(event, hook_event_name="SessionStart", source="compact")
        out = codex_context.codex_context_hook(str(ctx), start)["hookSpecificOutput"]
        text = out["additionalContext"]
        row = out["semanticUnitCompactionHandoff"]["folds"][0]
        assert len(text) <= 4096
        if count == 64:
            assert "64 omitted; consult canonical state" in text
            assert row["preserved_open_obligations"] == []
            assert row["omitted_open_obligations"] == 64
        else:
            assert all(fact in text for fact in facts)
            assert row["preserved_open_obligations"] == facts
        replay = codex_context.codex_context_hook(str(ctx), start)
        assert "semanticUnitCompactionHandoff" not in replay.get("hookSpecificOutput", {})



def test_reset_keeps_unrelated_staged_and_new_receipts_when_history_overlaps(tmp_path: Path) -> None:
    for transition in ("Interrupt", "PreCompact"):
        root = tmp_path / transition
        ctx = _seed_session_with_verified_fold(root, with_candidate=True)
        event = {"session_id": "sess-real-compact", "cwd": str(root)}
        state = codex_context._state(ctx)
        folds = state["semantic_unit_folds"]
        folds["second"] = {
            "operator": "FoldToReceipt", "todo_id": "todo_2", "turn_instance_id": "t2",
            "completion_receipt_id": "r2", "replacement_text": "Earlier review is still owed",
        }
        codex_context._save(ctx, state)
        codex_context.codex_context_hook(str(ctx), dict(event, hook_event_name="PreCompact"))
        state = codex_context._state(ctx)
        staged = state["compaction_fold_handoff"]
        # Simulate overlapping history after recovery. The first row is already
        # accounted for, but the adjacent receipt and new revision are distinct.
        staged["prior_delivered_tokens"] = staged["covered_tokens"][:1]
        state["semantic_unit_folds"] = {"second": {
            "operator": "FoldToReceipt", "todo_id": "todo_2", "turn_instance_id": "t3",
            "completion_receipt_id": "r3", "replacement_text": "New review is also owed",
        }}
        state["pending"] = {"ranges": {}}
        codex_context._save(ctx, state)
        codex_context.codex_context_hook(str(ctx), dict(event, hook_event_name=transition))
        after = codex_context._state(ctx)
        assert "semantic_unit_folds" not in after and "pending" not in after
        start = dict(event, hook_event_name="SessionStart", source="compact")
        out = codex_context.codex_context_hook(str(ctx), start)["hookSpecificOutput"]
        rows = out["semanticUnitCompactionHandoff"]["folds"]
        assert [row["completion_receipt_id"] for row in rows] == ["r2", "r3"]
        assert "Verified Todo 1" not in out["additionalContext"]
        assert "Earlier review is still owed" in out["additionalContext"]
        assert "New review is also owed" in out["additionalContext"]
        replay = codex_context.codex_context_hook(str(ctx), start)
        assert "semanticUnitCompactionHandoff" not in replay.get("hookSpecificOutput", {})


def test_staged_handoff_survives_partial_read_resets_without_restoring_authority(tmp_path: Path) -> None:
    from loopx.control_plane.turn_driver.decision_capture import write_decision_capture

    ctx = _seed_session_with_verified_fold(tmp_path, with_candidate=True)
    event = {"session_id": "sess-real-compact", "cwd": str(tmp_path)}

    def hook(name, **kwargs):
        return codex_context.codex_context_hook(str(ctx), dict(event, hook_event_name=name, **kwargs))

    hook("PreCompact")
    staged = codex_context._state(ctx)["compaction_fold_handoff"]
    path = ctx / "projection.json"
    digest = write_decision_capture(path, {"todo_id": "todo_1"})
    raw = path.read_bytes()
    state = codex_context._state(ctx)
    state["recovery"] = {
        "path": str(path), "sha256": digest, "total_bytes": len(raw),
        "target": {"context_epoch": state["context_epoch"]},
    }
    codex_context._save(ctx, state)
    page = {"schema_version": "context_capture_page_v1", "ok": True, "sha256": digest, "total_bytes": len(raw)}
    first = dict(page, offset=0, eof=False, content="{", next_offset=1)
    last = dict(page, offset=1, eof=True, content=raw[1:].decode(), next_offset=None)
    for failure in ("missing_cursor", "wrong_bytes", "interrupt"):
        hook("PostToolUse", tool_response=first)
        before = codex_context._state(ctx)
        assert before["pending"]
        if failure == "interrupt":
            hook("Interrupt")
        else:
            bad = dict(last)
            if failure == "missing_cursor":
                del bad["next_offset"]
            else:
                bad["content"] = "!" + bad["content"][1:]
            hook("PostToolUse", tool_response=bad)
        after = codex_context._state(ctx)
        assert after["context_epoch"] != before["context_epoch"]
        for key in ("candidate", "pending", "consumed_pointers", "semantic_unit_anchors", "semantic_unit_folds"):
            assert key not in after
        assert after["compaction_fold_handoff"]["target_epoch"] == after["context_epoch"]
        assert after["compaction_fold_handoff"]["additional_context"] == staged["additional_context"]

    # A valid retry must rebuild the baseline from scratch. Its compaction
    # rotates once more, with no raw folds left to reconstruct the handoff.
    hook("PostToolUse", tool_response=last)
    assert "candidate" not in codex_context._state(ctx)
    hook("PostToolUse", tool_response=first)
    assert codex_context._state(ctx)["candidate"]["capture_bytes_verified"] is True
    hook("PostCompact")
    out = hook("SessionStart", source="compact")["hookSpecificOutput"]
    assert staged["additional_context"] in out["additionalContext"]
    assert out["semanticUnitCompactionHandoff"]["folds"] == staged["folds"]
    assert "semanticUnitCompactionHandoff" not in hook("SessionStart", source="compact").get("hookSpecificOutput", {})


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


def test_missing_terminal_cursor_does_not_erase_staged_handoff(tmp_path: Path) -> None:
    from loopx.control_plane.turn_driver.decision_capture import write_decision_capture

    ctx = _seed_session_with_verified_fold(tmp_path, with_candidate=False)
    event = {"session_id": "sess-real-compact", "cwd": str(tmp_path)}
    codex_context.codex_context_hook(str(ctx), dict(event, hook_event_name="PreCompact"))
    state = codex_context._state(ctx)
    assert state["compaction_fold_handoff"]["delivered"] is False
    path = ctx / "projection.json"
    digest = write_decision_capture(path, {"todo_id": "todo_1"})
    content = path.read_bytes()
    state["recovery"] = {
        "target": {"context_epoch": state["context_epoch"]},
        "path": str(path), "sha256": digest, "total_bytes": len(content),
    }
    codex_context._save(ctx, state)
    page = {
        "schema_version": "context_capture_page_v1", "ok": True, "sha256": digest,
        "offset": 0, "total_bytes": len(content), "content": content.decode(), "eof": True,
    }
    codex_context.codex_context_hook(str(ctx), dict(event, hook_event_name="PostToolUse", tool_response=page))
    after = codex_context._state(ctx)
    assert "candidate" not in after
    start = dict(event, hook_event_name="SessionStart", source="compact")
    delivered = codex_context.codex_context_hook(str(ctx), start)
    assert "Verified Todo 1" in delivered["hookSpecificOutput"]["additionalContext"]
    codex_context.codex_context_hook(str(ctx), dict(event, hook_event_name="PostToolUse", tool_response=page))
    replay = codex_context.codex_context_hook(str(ctx), start)
    assert "semanticUnitCompactionHandoff" not in replay.get("hookSpecificOutput", {})
    assert after.get("compaction_fold_handoff") == state["compaction_fold_handoff"]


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


def test_rotation_keeps_pending_folds_without_reissuing_delivered_history(tmp_path: Path) -> None:
    from loopx.control_plane.turn_driver.decision_capture import write_decision_capture

    for stage_second in (False, True):
        root = tmp_path / str(stage_second)
        ctx = _seed_session_with_verified_fold(root, with_candidate=False)
        event = {"session_id": "sess-real-compact", "cwd": str(root)}

        def hook(name: str):
            return codex_context.codex_context_hook(str(ctx), dict(event, hook_event_name=name, source="compact"))

        first = hook("SessionStart")["hookSpecificOutput"]
        assert "Verified Todo 1" in first["additionalContext"]
        state = codex_context._state(ctx)
        epoch = state["context_epoch"]
        state["semantic_unit_folds"][f"todo_2:t2:r2:{epoch}"] = {
            "operator": "FoldToReceipt",
            "todo_id": "todo_2",
            "turn_instance_id": "t2",
            "completion_receipt_id": "r2",
            "replacement_text": "Todo 2 still owes review",
            "preserved_open_obligations": ["review"],
        }
        if stage_second:
            codex_context._save(ctx, state)
            hook("PreCompact")
            state = codex_context._state(ctx)
            assert state["compaction_fold_handoff"]["delivered"] is False
        # Exercise the capture reader and byte verification before rotation.
        path = ctx / "projection.json"
        digest = write_decision_capture(path, {"todo_id": "todo_2"})
        content = path.read_bytes()
        state["recovery"] = {
            "path": str(path), "sha256": digest, "total_bytes": len(content),
            "target": {"context_epoch": epoch},
        }
        codex_context._save(ctx, state)
        page = {
            "schema_version": "context_capture_page_v1", "ok": True, "sha256": digest,
            "total_bytes": len(content), "offset": 0, "eof": True, "next_offset": None, "content": content.decode(),
        }
        codex_context.codex_context_hook(str(ctx), dict(event, hook_event_name="PostToolUse", tool_response=page))
        assert codex_context._state(ctx)["candidate"]["capture_bytes_verified"] is True
        hook("PreCompact")
        hook("PostCompact")
        second = hook("SessionStart")["hookSpecificOutput"]
        assert codex_context._state(ctx)["context_epoch"] != epoch
        assert "Todo 2 still owes review" in second["additionalContext"]
        assert "Verified Todo 1" not in second["additionalContext"]
        assert [r["todo_id"] for r in second["semanticUnitCompactionHandoff"]["folds"]] == ["todo_2"]
        assert "semanticUnitCompactionHandoff" not in hook("SessionStart").get("hookSpecificOutput", {})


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

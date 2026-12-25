"""Fail-closed I/O, symlink, corruption, and dual-store boundary tests for todo_unit_settlement."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
from typing import Any

import pytest

from loopx.control_plane.turn_driver import todo_unit_settlement as tus


def _valid_state(scope_key: str, *, extra_fold: dict[str, object] | None = None) -> dict[str, object]:
    return {
        "schema_version": tus.SEMANTIC_UNIT_STORE_SCHEMA,
        "scope_key": scope_key,
        "anchors": {},
        "folds": {},
        "latest_committed_fold": extra_fold,
    }


def _seed_sqlite(sqlite_path: Path, scope_key: str, state: dict[str, object]) -> None:
    tus._write_sqlite_state(sqlite_path, scope_key, state)


def _sample_completion_record(
    *,
    goal_id: str = "demo-goal",
    agent_id: str = "codex-fixture",
    todo_id: str = "todo_fixture0001",
    turn_key: str = "turn-key-1",
    turn_instance_id: str = "turn-inst-1",
    completion_receipt_id: str = "cqr-1",
) -> dict[str, object]:
    return {
        "turn_key": turn_key,
        "goal_id": goal_id,
        "agent_id": agent_id,
        "todo_id": todo_id,
        "turn_instance_id": turn_instance_id,
        "completion_receipt_id": completion_receipt_id,
        "exit_code": 0,
    }


def test_read_store_state_fails_closed_on_corrupt_non_object_nan_and_scope_mismatch(
    tmp_path: Path,
) -> None:
    goal_root = tmp_path / "goal"
    scope_key = "demo-goal:codex-fixture:epoch-1"
    file_path, sqlite_path = tus._store_paths(goal_root, scope_key)
    file_path.parent.mkdir(parents=True, exist_ok=True)

    # 1. Non-object JSON must fail closed (never silently fall open or overwrite).
    for raw_text in ("[]", '"bad"', "null", "123", "{not-json", '{"schema_version": NaN}'):
        file_path.write_text(raw_text, encoding="utf-8")
        state, conflict = tus._read_store_state(file_path, sqlite_path, scope_key)
        assert (state, conflict) == ({}, True)
        assert file_path.read_text(encoding="utf-8") == raw_text

    # 2. Invalid UTF-8 bytes must fail closed without raising.
    file_path.write_bytes(b"\xff\xfe\x00\x01")
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)

    # 3. Mismatched scope_key or schema_version must fail closed.
    wrong_scope = _valid_state("other-goal:other-agent:epoch-9")
    file_path.write_text(json.dumps(wrong_scope), encoding="utf-8")
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)

    wrong_schema = {**_valid_state(scope_key), "schema_version": "other_schema_v9"}
    file_path.write_text(json.dumps(wrong_schema), encoding="utf-8")
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)

    # 4. Malformed container field shapes must fail closed.
    bad_anchors = {**_valid_state(scope_key), "anchors": ["not-a-dict"]}
    file_path.write_text(json.dumps(bad_anchors), encoding="utf-8")
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)

    bad_latest = {**_valid_state(scope_key), "latest_committed_fold": "not-a-dict"}
    file_path.write_text(json.dumps(bad_latest), encoding="utf-8")
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)


def test_read_store_state_fails_closed_on_symlinks_non_regular_and_oversized_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_root = tmp_path / "goal"
    scope_key = "demo-goal:codex-fixture:epoch-2"
    file_path, sqlite_path = tus._store_paths(goal_root, scope_key)
    file_path.parent.mkdir(parents=True, exist_ok=True)

    # Symlinked state file -> fail closed.
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_valid_state(scope_key)), encoding="utf-8")
    file_path.symlink_to(outside)
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)
    file_path.unlink()

    # Directory in place of state file -> fail closed.
    file_path.mkdir()
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)
    file_path.rmdir()

    # Oversized state file -> fail closed.
    monkeypatch.setattr(tus, "MAX_SEMANTIC_UNIT_STORE_BYTES", 64)
    file_path.write_text(json.dumps(_valid_state(scope_key)), encoding="utf-8")
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)


def test_read_and_save_store_state_fail_closed_on_symlinked_dir_and_sqlite_attacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Symlinked semantic_unit_fold directory.
    goal_root = tmp_path / "goal-dir-link"
    goal_root.mkdir()
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (goal_root / "semantic_unit_fold").symlink_to(outside_dir)
    scope_key = "demo-goal:codex-fixture:epoch-3"
    file_path, sqlite_path = tus._store_paths(goal_root, scope_key)

    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)
    with pytest.raises(ValueError, match="regular directory"):
        tus._save_store_state(file_path, sqlite_path, scope_key, _valid_state(scope_key))
    assert list(outside_dir.iterdir()) == []

    # 2. Symlinked sqlite store: _save_store_state must fail BEFORE mutating file_path.
    goal_root2 = tmp_path / "goal-sqlite-link"
    goal_root2.mkdir()
    file_path2, sqlite_path2 = tus._store_paths(goal_root2, scope_key)
    outside_db = tmp_path / "outside.sqlite"
    outside_db.write_bytes(b"")
    sqlite_path2.symlink_to(outside_db)

    assert tus._read_store_state(file_path2, sqlite_path2, scope_key) == ({}, True)
    with pytest.raises(ValueError, match="regular file"):
        tus._save_store_state(file_path2, sqlite_path2, scope_key, _valid_state(scope_key))
    assert not file_path2.exists()
    sqlite_path2.unlink()

    # 3. Symlinked -wal sidecar must fail closed BEFORE mutating file_path.
    wal_path = Path(f"{sqlite_path2}-wal")
    outside_wal = tmp_path / "outside-wal"
    outside_wal.write_bytes(b"")
    wal_path.symlink_to(outside_wal)
    assert tus._read_store_state(file_path2, sqlite_path2, scope_key) == ({}, True)
    with pytest.raises(ValueError, match="regular file"):
        tus._save_store_state(file_path2, sqlite_path2, scope_key, _valid_state(scope_key))
    assert not file_path2.exists()
    wal_path.unlink()

    # 4. Corrupt SQLite DB file must fail closed without raising sqlite3.DatabaseError.
    sqlite_path2.write_bytes(b"not-a-valid-sqlite-database-header")
    assert tus._read_store_state(file_path2, sqlite_path2, scope_key) == ({}, True)
    sqlite_path2.unlink()

    # 5. Oversized SQLite DB file must fail closed.
    _seed_sqlite(sqlite_path2, scope_key, _valid_state(scope_key))
    monkeypatch.setattr(tus, "MAX_SEMANTIC_UNIT_SQLITE_BYTES", 16)
    assert tus._read_store_state(file_path2, sqlite_path2, scope_key) == ({}, True)


def test_sqlite_row_corruption_digest_drift_and_readonly_shared_db_probe(tmp_path: Path) -> None:
    goal_root = tmp_path / "goal-sqlite-rows"
    scope_key = "demo-goal:codex-fixture:epoch-4"
    file_path, sqlite_path = tus._store_paths(goal_root, scope_key)

    # 1. Shared SQLite DB without semantic_unit_fold_records table reads cleanly without mutating schema.
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(sqlite_path)) as conn:
        conn.execute("CREATE TABLE other_table (id INTEGER PRIMARY KEY)")
        conn.commit()
    state, conflict = tus._read_store_state(file_path, sqlite_path, scope_key)
    assert conflict is False
    assert state["scope_key"] == scope_key
    with closing(sqlite3.connect(sqlite_path)) as conn:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'semantic_unit_fold_records'"
        ).fetchone()
    assert has_table is None

    # 2. Corrupt JSON in SQLite row fails closed without raising JSONDecodeError.
    valid = _valid_state(scope_key)
    _seed_sqlite(sqlite_path, scope_key, valid)
    with closing(sqlite3.connect(sqlite_path)) as conn:
        conn.execute(
            "UPDATE semantic_unit_fold_records SET state_json = '{corrupt' WHERE scope_key = ?",
            (scope_key,),
        )
        conn.commit()
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)

    # 3. Mismatched state_sha256 in SQLite row fails closed.
    _seed_sqlite(sqlite_path, scope_key, valid)
    with closing(sqlite3.connect(sqlite_path)) as conn:
        conn.execute(
            "UPDATE semantic_unit_fold_records SET state_sha256 = '0' WHERE scope_key = ?",
            (scope_key,),
        )
        conn.commit()
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)

    # 4. File vs SQLite digest divergence fails closed.
    tus._save_store_state(file_path, sqlite_path, scope_key, valid)
    diverged = _valid_state(scope_key, extra_fold={"operator": "KeepRaw"})
    tus._write_file_state(file_path, diverged)
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)


def test_dual_store_crash_heal_and_private_permissions(tmp_path: Path) -> None:
    goal_root = tmp_path / "goal-heal"
    scope_key = "demo-goal:codex-fixture:epoch-5"
    file_path, sqlite_path = tus._store_paths(goal_root, scope_key)
    expected = _valid_state(scope_key, extra_fold={"operator": "FoldToReceipt", "todo_id": "todo_1"})

    # File-only heals SQLite.
    tus._write_file_state(file_path, expected)
    assert not sqlite_path.exists()
    loaded, conflict = tus._read_store_state(file_path, sqlite_path, scope_key)
    assert conflict is False
    assert loaded == expected
    assert sqlite_path.exists()
    if os.name == "posix":
        assert stat.S_IMODE(file_path.parent.lstat().st_mode) == 0o700
        assert stat.S_IMODE(file_path.lstat().st_mode) == 0o600
        assert stat.S_IMODE(sqlite_path.lstat().st_mode) == 0o600
    assert [p for p in file_path.parent.iterdir() if ".tmp" in p.name] == []

    # SQLite-only heals File.
    file_path.unlink()
    loaded2, conflict2 = tus._read_store_state(file_path, sqlite_path, scope_key)
    assert conflict2 is False
    assert loaded2 == expected
    assert file_path.exists()


def test_write_immutable_completion_source_file_hardening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_root = tmp_path / "goal-receipt"
    record = _sample_completion_record()
    turn_key = str(record["turn_key"])

    # Normal creation + idempotent retry.
    ref1 = tus._write_immutable_completion_source_file(
        goal_root, turn_key=turn_key, completion_record=record,
    )
    receipt_path = Path(ref1["path"])
    assert receipt_path.is_file() and not receipt_path.is_symlink()
    if os.name == "posix":
        assert stat.S_IMODE(receipt_path.lstat().st_mode) == 0o600
        assert stat.S_IMODE(receipt_path.parent.lstat().st_mode) == 0o700
    ref2 = tus._write_immutable_completion_source_file(
        goal_root, turn_key=turn_key, completion_record=record,
    )
    assert ref2 == ref1

    # Tampered existing receipt with mismatched todo_id must fail closed.
    tampered = {**record, "todo_id": "todo_hijacked"}
    receipt_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="todo_id mismatch"):
        tus._write_immutable_completion_source_file(
            goal_root, turn_key=turn_key, completion_record=record,
        )

    # Corrupt JSON in existing receipt must fail closed.
    receipt_path.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError):
        tus._write_immutable_completion_source_file(
            goal_root, turn_key=turn_key, completion_record=record,
        )

    # Symlinked receipt file must fail closed.
    outside = tmp_path / "outside-receipt.json"
    outside.write_text(json.dumps(record), encoding="utf-8")
    receipt_path.unlink()
    receipt_path.symlink_to(outside)
    with pytest.raises(ValueError, match="regular file"):
        tus._write_immutable_completion_source_file(
            goal_root, turn_key=turn_key, completion_record=record,
        )
    receipt_path.unlink()

    # Symlinked receipts directory must fail closed.
    receipts_dir = goal_root / "semantic_unit_fold" / "receipts"
    receipts_dir.rmdir()
    outside_receipts = tmp_path / "outside-receipts"
    outside_receipts.mkdir()
    receipts_dir.symlink_to(outside_receipts)
    with pytest.raises(ValueError, match="regular directory"):
        tus._write_immutable_completion_source_file(
            goal_root, turn_key=turn_key, completion_record=record,
        )
    receipts_dir.unlink()

    # Oversized receipt must fail closed.
    monkeypatch.setattr(tus, "MAX_COMPLETION_SOURCE_BYTES", 32)
    with pytest.raises(ValueError, match="maximum allowed size"):
        tus._write_immutable_completion_source_file(
            goal_root, turn_key=turn_key, completion_record=record,
        )


def test_native_source_matches_rejects_oversized_nan_and_symlinked_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime_root = tmp_path / "runtime"
    goal_id = "demo-goal"
    agent_id = "codex-fixture"
    todo_id = "todo_fixture0001"
    turn_key = "sha256:" + "a" * 64
    turn_instance_id = "turn-inst-native-1"
    receipt_id = "cqr-native-1"
    goal_state_root = runtime_root / "goals" / goal_id
    record = _sample_completion_record(
        goal_id=goal_id,
        agent_id=agent_id,
        todo_id=todo_id,
        turn_key=turn_key,
        turn_instance_id=turn_instance_id,
        completion_receipt_id=receipt_id,
    )
    source_ref = tus._write_immutable_completion_source_file(
        goal_state_root, turn_key=turn_key, completion_record=record,
    )
    proof = {
        "before_turn_id": "turn-0",
        "native_input_sha256": "b" * 64,
        "native_session_sha256": "c" * 64,
    }
    from loopx.control_plane.turn_driver.journal_store import (
        LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
        turn_journal_path,
    )

    journal_file = turn_journal_path(runtime_root, goal_id=goal_id, turn_key=turn_key)
    journal_file.parent.mkdir(parents=True, exist_ok=True)
    journal_payload = {
        "schema_version": LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
        "goal_id": goal_id,
        "turn_key": turn_key,
        "status": "committed",
        "result_kind": "validated_completion",
        "writeback": {"ok": True, "completion": {"todo_id": todo_id}},
        "quota_spend": {"ok": True},
        "native_revert_anchor": proof,
    }
    journal_file.write_text(json.dumps(journal_payload), encoding="utf-8")

    receipt_mu: dict[str, Any] = {
        "todo_id": todo_id,
        "turn_instance_id": turn_instance_id,
        "completion_receipt_id": receipt_id,
        "source_ref": source_ref,
    }
    fold: dict[str, Any] = {
        "operator": "FoldToReceipt",
        "todo_id": todo_id,
        "turn_instance_id": turn_instance_id,
        "reclaim_bounds": dict(proof),
        "receipt_mu": receipt_mu,
    }
    assert tus._native_source_matches(fold, goal_state_root, goal_id, agent_id) is True

    # Oversized receipt fails closed.
    orig_max_source = tus.MAX_COMPLETION_SOURCE_BYTES
    monkeypatch.setattr(tus, "MAX_COMPLETION_SOURCE_BYTES", 16)
    assert tus._native_source_matches(fold, goal_state_root, goal_id, agent_id) is False
    monkeypatch.setattr(tus, "MAX_COMPLETION_SOURCE_BYTES", orig_max_source)

    # Symlinked turn journal fails closed.
    outside_journal = tmp_path / "outside-journal.json"
    outside_journal.write_text(json.dumps(journal_payload), encoding="utf-8")
    journal_file.unlink()
    journal_file.symlink_to(outside_journal)
    assert tus._native_source_matches(fold, goal_state_root, goal_id, agent_id) is False
    journal_file.unlink()
    journal_file.write_text(json.dumps(journal_payload), encoding="utf-8")

    # Symlinked receipt fails closed.
    receipt_path = Path(source_ref["path"])
    outside_receipt = tmp_path / "outside-native-receipt.json"
    outside_receipt.write_bytes(receipt_path.read_bytes())
    receipt_path.unlink()
    receipt_path.symlink_to(outside_receipt)
    assert tus._native_source_matches(fold, goal_state_root, goal_id, agent_id) is False
    receipt_path.unlink()

    # NaN in receipt fails closed even if sha256 matches raw bytes.
    nan_bytes = b'{"turn_key": NaN}'
    receipt_path.write_bytes(nan_bytes)
    nan_fold = {
        **fold,
        "receipt_mu": {
            **receipt_mu,
            "source_ref": {"path": str(receipt_path), "sha256": hashlib.sha256(nan_bytes).hexdigest()},
        },
    }
    assert tus._native_source_matches(nan_fold, goal_state_root, goal_id, agent_id) is False


def test_prepare_and_commit_fail_closed_on_symlinked_dir_corrupt_store_and_save_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-goal"
    agent_id = "codex-fixture"
    todo1 = "todo_fixture0001"
    todo2 = "todo_fixture0002"
    epoch = "epoch-fail-closed-e2e"
    goal_root = tmp_path / "runtime" / "goals" / goal_id
    journal_path = goal_root / "turns" / "turn-1.json"
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    plan: dict[str, Any] = {
        "schema_version": "loopx_turn_plan_v1",
        "host": {"kind": "codex-cli"},
        "session": {"context_policy": {"mode": "resume"}, "action": "resume"},
        "transaction": {"turn_key": "turn-1"},
    }
    fold_opt = {
        "enabled": True,
        "context_epoch": epoch,
        "todo_id": todo2,
        "turn_instance_id": "turn-inst-2",
    }
    existing_fold = {
        "operator": "FoldToReceipt",
        "todo_id": todo1,
        "turn_instance_id": "turn-inst-1",
        "context_epoch": epoch,
        "prefix_digest": "a" * 64,
        "preserved_failure_facts": ["failure-fact-1"],
        "preserved_open_obligations": ["obligation-1"],
        "replacement_text": "folded summary",
    }
    request = {
        "parent_prefix": {"policy": "preserve-Q"},
        "exploratory_context": [{"todo_id": todo1, "text": "raw trace"}],
    }

    # 1. Symlinked semantic_unit_fold directory: prepare fails closed to KeepRaw without touching target.
    outside_dir = tmp_path / "outside-fold-dir"
    outside_dir.mkdir()
    (goal_root / "semantic_unit_fold").symlink_to(outside_dir)
    meta, updated_req = tus.prepare_turn_semantic_unit_context(
        plan=plan,
        request=request,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="turn-2",
        settlement_lineage={"todo_id": todo2},
        options={"semantic_unit_fold": fold_opt, "host": "codex-cli"},
        existing_journal={"semantic_unit_fold": existing_fold},
        needs_host=True,
    )
    assert meta is not None
    fold_meta = meta["semantic_unit_fold"]
    assert isinstance(fold_meta, dict)
    assert fold_meta["operator"] == "KeepRaw"
    assert fold_meta["fallback_reason"] == "store_digest_conflict"
    assert "semantic_unit_anchor" not in meta
    assert updated_req["exploratory_context"] == request["exploratory_context"]
    assert list(outside_dir.iterdir()) == []

    # 2. Commit also fails closed (returns None) on symlinked semantic_unit_fold directory.
    settled = {"ok": True, "status": "committed", "effects": {"quota_spent": True}}
    result = {"result_kind": "validated_completion", "summary": "done"}
    journal = {"request": request, "writeback": {"ok": True, "completion": {"todo_id": todo1}}}
    commit_out = tus.commit_turn_semantic_unit_fold_after_settlement(
        settled=settled,
        result=result,
        journal=journal,
        plan=plan,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="turn-1",
        settlement_lineage={"todo_id": todo1},
        options={"semantic_unit_fold": {**fold_opt, "todo_id": todo1, "turn_instance_id": "turn-inst-1"}},
    )
    assert commit_out is None
    assert list(outside_dir.iterdir()) == []
    (goal_root / "semantic_unit_fold").unlink()

    # 3. Commit must NOT sync codex_context when _save_store_state fails.
    sync_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        tus, "_sync_codex_context_if_configured",
        lambda **kwargs: sync_calls.append(dict(kwargs)),
    )
    monkeypatch.setattr(
        tus, "_evaluate_semantic_unit_fold",
        lambda **kwargs: {
            "operator": "FoldToReceipt",
            "todo_id": todo1,
            "turn_instance_id": "turn-inst-1",
            "context_epoch": epoch,
            "replacement_text": "folded",
        },
    )
    monkeypatch.setattr(
        tus, "_save_store_state",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )
    commit_fail = tus.commit_turn_semantic_unit_fold_after_settlement(
        settled=settled,
        result=result,
        journal=journal,
        plan=plan,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key="turn-1",
        settlement_lineage={"todo_id": todo1},
        options={"semantic_unit_fold": {**fold_opt, "todo_id": todo1, "turn_instance_id": "turn-inst-1"}},
    )
    assert commit_fail is None
    assert sync_calls == []

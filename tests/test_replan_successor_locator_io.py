"""Fail-closed I/O tests for replan successor turn locators."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat

import pytest

from loopx.control_plane.quota.settlement import SettlementIdentity
from loopx.control_plane.turn_driver.replan_successor_publication import (
    REPLAN_SUCCESSOR_LOCATOR_SCHEMA_VERSION,
    _MAX_REPLAN_SUCCESSOR_LOCATOR_BYTES,
    _load_replan_successor_locator_doc,
    _safe_existing_locator_dir,
    remove_replan_successor_turn_locator,
    save_replan_successor_turn_locator,
)

_TURN_KEY = "sha256:" + "a" * 64
_TODO_ID = "todo_abc123456789"


def _identity(goal_id: str = "goal-locator-fixture") -> SettlementIdentity:
    return SettlementIdentity(
        goal_id=goal_id,
        agent_id="codex-fixture",
        todo_id="",
        turn_instance_id="turn-replan-locator-1",
        replan_obligation_id="replan-0123456789abcdef",
    )


def _valid_locator_payload(goal_id: str = "goal-locator-fixture") -> dict[str, object]:
    return {
        "schema_version": REPLAN_SUCCESSOR_LOCATOR_SCHEMA_VERSION,
        "goal_id": goal_id,
        "agent_id": "codex-fixture",
        "todo_id": _TODO_ID,
        "turn_key": _TURN_KEY,
        "replan_obligation_id": "replan-0123456789abcdef",
        "turn_instance_id": "turn-replan-locator-1",
        "requested_outcome_id": "outcome_primary",
    }


def test_locator_save_load_remove_roundtrip_and_normalized_todo_id(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    sid = _identity()
    saved = save_replan_successor_turn_locator(
        registry_path=None,
        runtime_root=runtime,
        settlement_identity=sid,
        todo_id=f"  {_TODO_ID}  ",
        turn_key=_TURN_KEY,
        requested_outcome_id="  outcome_primary  ",
    )
    assert saved == runtime / "goals" / sid.goal_id / "replan-successors" / f"{_TODO_ID}.json"
    if os.name != "nt":
        assert stat.S_IMODE(os.lstat(saved).st_mode) == 0o600
        assert stat.S_IMODE(os.lstat(saved.parent).st_mode) == 0o700

    loaded = _load_replan_successor_locator_doc(runtime, goal_id=sid.goal_id, todo_id=_TODO_ID)
    assert loaded == _valid_locator_payload(sid.goal_id)

    remove_replan_successor_turn_locator(
        registry_path=None,
        runtime_root=runtime,
        goal_id=sid.goal_id,
        todo_id=_TODO_ID,
    )
    assert not saved.exists()
    assert _load_replan_successor_locator_doc(runtime, goal_id=sid.goal_id, todo_id=_TODO_ID) is None


@pytest.mark.parametrize("symlink_segment", ["goals", "goal", "replan-successors"])
def test_locator_rejects_symlinked_ancestor_directories(tmp_path: Path, symlink_segment: str) -> None:
    sid = _identity()
    outside = tmp_path / "outside"
    if symlink_segment == "goals":
        target_dir = outside / sid.goal_id / "replan-successors"
        target_dir.mkdir(parents=True)
        runtime = tmp_path / "runtime"
        runtime.mkdir()
        (runtime / "goals").symlink_to(outside)
    elif symlink_segment == "goal":
        target_dir = outside / "replan-successors"
        target_dir.mkdir(parents=True)
        runtime = tmp_path / "runtime"
        (runtime / "goals").mkdir(parents=True)
        (runtime / "goals" / sid.goal_id).symlink_to(outside)
    else:
        target_dir = outside
        target_dir.mkdir(parents=True)
        runtime = tmp_path / "runtime"
        (runtime / "goals" / sid.goal_id).mkdir(parents=True)
        (runtime / "goals" / sid.goal_id / "replan-successors").symlink_to(outside)

    outside_file = target_dir / f"{_TODO_ID}.json"
    outside_file.write_text(json.dumps(_valid_locator_payload(sid.goal_id)), encoding="utf-8")

    assert _safe_existing_locator_dir(runtime, goal_id=sid.goal_id) is None
    assert _load_replan_successor_locator_doc(runtime, goal_id=sid.goal_id, todo_id=_TODO_ID) is None

    with pytest.raises(ValueError, match="symlink or non-directory"):
        save_replan_successor_turn_locator(
            registry_path=None,
            runtime_root=runtime,
            settlement_identity=sid,
            todo_id=_TODO_ID,
            turn_key=_TURN_KEY,
        )

    remove_replan_successor_turn_locator(
        registry_path=None,
        runtime_root=runtime,
        goal_id=sid.goal_id,
        todo_id=_TODO_ID,
    )
    assert outside_file.is_file()
    assert json.loads(outside_file.read_text(encoding="utf-8")) == _valid_locator_payload(sid.goal_id)


def test_locator_rejects_symlink_and_non_regular_leaf_entries(tmp_path: Path) -> None:
    sid = _identity()

    # 1. Symlinked leaf (live and dangling) must be rejected on save/load and never unlinked on remove.
    rt_link = tmp_path / "rt-link"
    loc_dir = rt_link / "goals" / sid.goal_id / "replan-successors"
    loc_dir.mkdir(parents=True)
    outside_target = tmp_path / "outside.json"
    outside_target.write_text(json.dumps(_valid_locator_payload(sid.goal_id)), encoding="utf-8")
    link_leaf = loc_dir / f"{_TODO_ID}.json"
    link_leaf.symlink_to(outside_target)

    assert _load_replan_successor_locator_doc(rt_link, goal_id=sid.goal_id, todo_id=_TODO_ID) is None
    with pytest.raises(ValueError, match="must not be a symlink"):
        save_replan_successor_turn_locator(
            registry_path=None,
            runtime_root=rt_link,
            settlement_identity=sid,
            todo_id=_TODO_ID,
            turn_key=_TURN_KEY,
        )
    remove_replan_successor_turn_locator(
        registry_path=None, runtime_root=rt_link, goal_id=sid.goal_id, todo_id=_TODO_ID,
    )
    assert link_leaf.is_symlink()
    assert outside_target.is_file()

    # Dangling symlink leaf.
    outside_target.unlink()
    assert _load_replan_successor_locator_doc(rt_link, goal_id=sid.goal_id, todo_id=_TODO_ID) is None
    with pytest.raises(ValueError, match="must not be a symlink"):
        save_replan_successor_turn_locator(
            registry_path=None,
            runtime_root=rt_link,
            settlement_identity=sid,
            todo_id=_TODO_ID,
            turn_key=_TURN_KEY,
        )
    remove_replan_successor_turn_locator(
        registry_path=None, runtime_root=rt_link, goal_id=sid.goal_id, todo_id=_TODO_ID,
    )
    assert link_leaf.is_symlink()

    # 2. Directory at leaf path fails closed on save/load and does not crash remove.
    rt_dir = tmp_path / "rt-dir"
    dir_leaf = rt_dir / "goals" / sid.goal_id / "replan-successors" / f"{_TODO_ID}.json"
    dir_leaf.mkdir(parents=True)
    assert _load_replan_successor_locator_doc(rt_dir, goal_id=sid.goal_id, todo_id=_TODO_ID) is None
    with pytest.raises(ValueError, match="must be a regular file"):
        save_replan_successor_turn_locator(
            registry_path=None,
            runtime_root=rt_dir,
            settlement_identity=sid,
            todo_id=_TODO_ID,
            turn_key=_TURN_KEY,
        )
    remove_replan_successor_turn_locator(
        registry_path=None, runtime_root=rt_dir, goal_id=sid.goal_id, todo_id=_TODO_ID,
    )
    assert dir_leaf.is_dir()

    # 3. FIFO at leaf path must not block on load or be replaced/unlinked.
    if hasattr(os, "mkfifo"):
        rt_fifo = tmp_path / "rt-fifo"
        fifo_dir = rt_fifo / "goals" / sid.goal_id / "replan-successors"
        fifo_dir.mkdir(parents=True)
        fifo_leaf = fifo_dir / f"{_TODO_ID}.json"
        os.mkfifo(fifo_leaf)
        assert _load_replan_successor_locator_doc(rt_fifo, goal_id=sid.goal_id, todo_id=_TODO_ID) is None
        with pytest.raises(ValueError, match="must be a regular file"):
            save_replan_successor_turn_locator(
                registry_path=None,
                runtime_root=rt_fifo,
                settlement_identity=sid,
                todo_id=_TODO_ID,
                turn_key=_TURN_KEY,
            )
        remove_replan_successor_turn_locator(
            registry_path=None, runtime_root=rt_fifo, goal_id=sid.goal_id, todo_id=_TODO_ID,
        )
        assert stat.S_ISFIFO(os.lstat(fifo_leaf).st_mode)


def test_locator_load_rejects_oversized_and_malformed_field_types(tmp_path: Path) -> None:
    sid = _identity()
    runtime = tmp_path / "runtime"
    loc_dir = runtime / "goals" / sid.goal_id / "replan-successors"
    loc_dir.mkdir(parents=True)
    leaf = loc_dir / f"{_TODO_ID}.json"

    # Oversized locator document (> 16 KiB) fails closed.
    oversized = _valid_locator_payload(sid.goal_id)
    oversized["padding"] = "x" * (_MAX_REPLAN_SUCCESSOR_LOCATOR_BYTES + 256)
    leaf.write_text(json.dumps(oversized), encoding="utf-8")
    assert _load_replan_successor_locator_doc(runtime, goal_id=sid.goal_id, todo_id=_TODO_ID) is None

    # Non-string optional fields fail closed.
    for field in ("turn_instance_id", "requested_outcome_id"):
        bad = _valid_locator_payload(sid.goal_id)
        bad[field] = 12345
        leaf.write_text(json.dumps(bad), encoding="utf-8")
        assert _load_replan_successor_locator_doc(runtime, goal_id=sid.goal_id, todo_id=_TODO_ID) is None

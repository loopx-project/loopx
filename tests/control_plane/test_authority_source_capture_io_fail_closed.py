"""Fail-closed regular-file checks for coordination source capture I/O."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from loopx.control_plane.coordination.authority_source_capture import (
    _UnsafeRegularFileError,
    _read_regular_bytes,
    _source_lease_bytes,
    build_runtime_shadow_source_snapshot,
)
from loopx.control_plane.coordination.shadow_management import ShadowManagementError
from loopx.rollout_event_log import rollout_event_log_path


def test_read_regular_bytes_accepts_regular_and_rejects_symlinks_hard_links_dirs_and_oversized(
    tmp_path: Path,
) -> None:
    if os.name == "nt":
        pytest.skip("POSIX symlink and hard-link semantics")

    regular = tmp_path / "regular.json"
    regular.write_bytes(b'{"ok":true}')
    assert _read_regular_bytes(regular) == b'{"ok":true}'

    with pytest.raises(_UnsafeRegularFileError):
        _read_regular_bytes(regular, max_bytes=4)

    subdir = tmp_path / "subdir"
    subdir.mkdir()
    with pytest.raises(_UnsafeRegularFileError):
        _read_regular_bytes(subdir)

    live_link = tmp_path / "live-link.json"
    live_link.symlink_to(regular)
    with pytest.raises(_UnsafeRegularFileError):
        _read_regular_bytes(live_link)

    dangling_link = tmp_path / "dangling-link.json"
    dangling_link.symlink_to(tmp_path / "missing.json")
    with pytest.raises(_UnsafeRegularFileError):
        _read_regular_bytes(dangling_link)

    alias = tmp_path / "hardlink.json"
    os.link(regular, alias)
    with pytest.raises(_UnsafeRegularFileError):
        _read_regular_bytes(regular)
    assert _read_regular_bytes(regular, allow_hard_links=True) == b'{"ok":true}'
    alias.unlink()


def test_source_lease_bytes_rejects_hard_links_and_symlinks(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX symlink and hard-link semantics")

    lease = tmp_path / "todo_1.json"
    lease.write_text('{"goal_id":"goal-a","todo_id":"todo_1"}', encoding="utf-8")
    assert _source_lease_bytes(lease) == lease.read_bytes()

    alias = tmp_path / "todo_1_alias.json"
    os.link(lease, alias)
    with pytest.raises(ShadowManagementError, match="source_lease_inventory_invalid"):
        _source_lease_bytes(lease)
    alias.unlink()

    sym = tmp_path / "todo_sym.json"
    sym.symlink_to(lease)
    with pytest.raises(ShadowManagementError, match="source_lease_inventory_invalid"):
        _source_lease_bytes(sym)


def test_snapshot_read_evidence_fails_closed_on_dangling_symlink_rollout_log(
    tmp_path: Path,
) -> None:
    if os.name == "nt":
        pytest.skip("POSIX symlink semantics")

    repo = tmp_path / "repo"
    repo.mkdir()
    state_path = repo / "ACTIVE_GOAL_STATE.md"
    state_path.write_text("# Active Goal State\n\n## Agent Todo\n", encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    registry_path = tmp_path / "registry.json"
    goal = {
        "id": "goal-a",
        "repo": str(repo),
        "state_file": str(state_path),
        "agents": [{"id": "antigravity"}],
    }
    registry_path.write_text(
        json.dumps({"schema_version": "loopx_registry_v1", "runtime_root": str(runtime_root), "goals": [goal]}),
        encoding="utf-8",
    )

    rollout_path = rollout_event_log_path(runtime_root, "goal-a")
    rollout_path.parent.mkdir(parents=True, exist_ok=True)
    rollout_path.symlink_to(tmp_path / "missing-rollout.jsonl")

    with pytest.raises(ShadowManagementError, match="source_changed_retry"):
        build_runtime_shadow_source_snapshot(
            goal=goal,
            runtime_root=runtime_root,
            state_path=state_path,
            registry_path=registry_path,
        )

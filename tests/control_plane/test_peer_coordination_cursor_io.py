"""Fail-closed I/O tests for peer coordination digest cursors."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat

import pytest

from loopx.control_plane.goals.peer_coordination_digest_source import (
    PEER_COORDINATION_CURSOR_SCHEMA,
    _MAX_PEER_COORDINATION_CURSOR_BYTES,
    commit_displayed_peer_coordination_cursor,
    peer_coordination_cursor_path,
    read_peer_coordination_cursor_state,
    write_peer_coordination_cursor,
)

_GOAL_ID = "goal-cursor-io"
_AGENT_ID = "agent-a"


def _cursor_payload(
    *, goal_id: str = _GOAL_ID, agent_id: str = _AGENT_ID
) -> dict[str, object]:
    return {
        "schema_version": PEER_COORDINATION_CURSOR_SCHEMA,
        "goal_id": goal_id,
        "agent_id": agent_id,
        "seen_opportunity_ids": ["opp:1"],
        "delivered_turn_ids": ["turn-1"],
    }


def test_cursor_roundtrip_private_permissions_and_invalid_segments(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    assert (
        write_peer_coordination_cursor(
            runtime,
            goal_id=_GOAL_ID,
            agent_id=_AGENT_ID,
            seen_opportunity_ids=["opp:1"],
            delivered_turn_ids=["turn-1"],
        )
        is True
    )
    cursor = peer_coordination_cursor_path(runtime, goal_id=_GOAL_ID, agent_id=_AGENT_ID)
    if os.name != "nt":
        assert stat.S_IMODE(os.lstat(cursor).st_mode) == 0o600
        assert stat.S_IMODE(os.lstat(cursor.parent).st_mode) == 0o700
    assert read_peer_coordination_cursor_state(
        runtime, goal_id=_GOAL_ID, agent_id=_AGENT_ID
    ) == (["opp:1"], ["turn-1"])

    # No-op write returns False.
    assert (
        write_peer_coordination_cursor(
            runtime,
            goal_id=_GOAL_ID,
            agent_id=_AGENT_ID,
            seen_opportunity_ids=["opp:1"],
            delivered_turn_ids=["turn-1"],
        )
        is False
    )

    # Null byte, dot, and traversal goal_ids are rejected.
    for bad_goal in ("goal\x00evil", ".", "..", "a/b"):
        with pytest.raises(ValueError):
            peer_coordination_cursor_path(runtime, goal_id=bad_goal, agent_id=_AGENT_ID)


@pytest.mark.parametrize("symlink_segment", ["goals", "goal", "peer-coordination-cursors"])
def test_cursor_rejects_symlinked_ancestor_directories(
    tmp_path: Path, symlink_segment: str
) -> None:
    outside = tmp_path / "outside"
    if symlink_segment == "goals":
        target_dir = outside / _GOAL_ID / "peer-coordination-cursors"
        target_dir.mkdir(parents=True)
        runtime = tmp_path / "runtime"
        runtime.mkdir()
        (runtime / "goals").symlink_to(outside)
    elif symlink_segment == "goal":
        target_dir = outside / "peer-coordination-cursors"
        target_dir.mkdir(parents=True)
        runtime = tmp_path / "runtime"
        (runtime / "goals").mkdir(parents=True)
        (runtime / "goals" / _GOAL_ID).symlink_to(outside)
    else:
        target_dir = outside
        target_dir.mkdir(parents=True)
        runtime = tmp_path / "runtime"
        (runtime / "goals" / _GOAL_ID).mkdir(parents=True)
        (runtime / "goals" / _GOAL_ID / "peer-coordination-cursors").symlink_to(outside)

    outside_file = target_dir / f"{_AGENT_ID}.json"
    outside_file.write_text(json.dumps(_cursor_payload()), encoding="utf-8")

    # Read fails open to empty without following symlinked ancestor.
    assert read_peer_coordination_cursor_state(
        runtime, goal_id=_GOAL_ID, agent_id=_AGENT_ID
    ) == ([], [])

    # Direct write fails closed with ValueError.
    with pytest.raises(ValueError, match="symlink or non-directory"):
        write_peer_coordination_cursor(
            runtime,
            goal_id=_GOAL_ID,
            agent_id=_AGENT_ID,
            seen_opportunity_ids=["opp:2"],
        )

    # Commit fails closed without writing cursor or creating .lock outside runtime_root.
    assert (
        commit_displayed_peer_coordination_cursor(
            runtime,
            goal_id=_GOAL_ID,
            agent_id=_AGENT_ID,
            active_opportunity_ids=["opp:2"],
            displayed_opportunity_ids=["opp:2"],
            turn_instance_id="turn-2",
        )
        is False
    )
    assert not (target_dir / f"{_AGENT_ID}.json.lock").exists()
    assert json.loads(outside_file.read_text(encoding="utf-8")) == _cursor_payload()


def test_cursor_rejects_symlink_and_non_regular_leaves(tmp_path: Path) -> None:
    # 1. Symlinked leaf (live and dangling).
    rt_link = tmp_path / "rt-link"
    cdir = rt_link / "goals" / _GOAL_ID / "peer-coordination-cursors"
    cdir.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_cursor_payload()), encoding="utf-8")
    link_leaf = cdir / f"{_AGENT_ID}.json"
    link_leaf.symlink_to(outside)

    assert read_peer_coordination_cursor_state(
        rt_link, goal_id=_GOAL_ID, agent_id=_AGENT_ID
    ) == ([], [])
    with pytest.raises(ValueError, match="must not be a symlink"):
        write_peer_coordination_cursor(
            rt_link,
            goal_id=_GOAL_ID,
            agent_id=_AGENT_ID,
            seen_opportunity_ids=["opp:2"],
        )
    assert (
        commit_displayed_peer_coordination_cursor(
            rt_link,
            goal_id=_GOAL_ID,
            agent_id=_AGENT_ID,
            active_opportunity_ids=["opp:2"],
            displayed_opportunity_ids=["opp:2"],
            turn_instance_id="turn-2",
        )
        is False
    )
    assert link_leaf.is_symlink()

    outside.unlink()
    assert read_peer_coordination_cursor_state(
        rt_link, goal_id=_GOAL_ID, agent_id=_AGENT_ID
    ) == ([], [])
    with pytest.raises(ValueError, match="must not be a symlink"):
        write_peer_coordination_cursor(
            rt_link,
            goal_id=_GOAL_ID,
            agent_id=_AGENT_ID,
            seen_opportunity_ids=["opp:2"],
        )

    # 2. Directory leaf.
    rt_dir = tmp_path / "rt-dir"
    dir_leaf = rt_dir / "goals" / _GOAL_ID / "peer-coordination-cursors" / f"{_AGENT_ID}.json"
    dir_leaf.mkdir(parents=True)
    assert read_peer_coordination_cursor_state(
        rt_dir, goal_id=_GOAL_ID, agent_id=_AGENT_ID
    ) == ([], [])
    with pytest.raises(ValueError, match="must be a regular file"):
        write_peer_coordination_cursor(
            rt_dir,
            goal_id=_GOAL_ID,
            agent_id=_AGENT_ID,
            seen_opportunity_ids=["opp:2"],
        )
    assert (
        commit_displayed_peer_coordination_cursor(
            rt_dir,
            goal_id=_GOAL_ID,
            agent_id=_AGENT_ID,
            active_opportunity_ids=["opp:2"],
            displayed_opportunity_ids=["opp:2"],
            turn_instance_id="turn-2",
        )
        is False
    )

    # 3. FIFO leaf does not block read or write.
    if hasattr(os, "mkfifo"):
        rt_fifo = tmp_path / "rt-fifo"
        fifo_dir = rt_fifo / "goals" / _GOAL_ID / "peer-coordination-cursors"
        fifo_dir.mkdir(parents=True)
        fifo_leaf = fifo_dir / f"{_AGENT_ID}.json"
        os.mkfifo(fifo_leaf)
        assert read_peer_coordination_cursor_state(
            rt_fifo, goal_id=_GOAL_ID, agent_id=_AGENT_ID
        ) == ([], [])
        with pytest.raises(ValueError, match="must be a regular file"):
            write_peer_coordination_cursor(
                rt_fifo,
                goal_id=_GOAL_ID,
                agent_id=_AGENT_ID,
                seen_opportunity_ids=["opp:2"],
            )


def test_cursor_read_rejects_mismatched_agent_id_and_oversized_file(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    cdir = runtime / "goals" / _GOAL_ID / "peer-coordination-cursors"
    cdir.mkdir(parents=True)
    leaf = cdir / f"{_AGENT_ID}.json"

    # Mismatched agent_id fails closed to empty.
    leaf.write_text(json.dumps(_cursor_payload(agent_id="agent-b")), encoding="utf-8")
    assert read_peer_coordination_cursor_state(
        runtime, goal_id=_GOAL_ID, agent_id=_AGENT_ID
    ) == ([], [])

    # Oversized cursor document fails closed to empty.
    oversized = _cursor_payload()
    oversized["padding"] = "x" * (_MAX_PEER_COORDINATION_CURSOR_BYTES + 256)
    leaf.write_text(json.dumps(oversized), encoding="utf-8")
    assert read_peer_coordination_cursor_state(
        runtime, goal_id=_GOAL_ID, agent_id=_AGENT_ID
    ) == ([], [])

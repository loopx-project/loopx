"""Fail-closed regular-file checks for managed-session execution_facts I/O."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from loopx.control_plane.agents.execution_facts import (
    _MAX_MANAGED_SESSION_BYTES,
    _read_managed_session_json,
)


def test_read_managed_session_json_accepts_regular_and_rejects_symlinks_hard_links_dirs_and_oversized(
    tmp_path: Path,
) -> None:
    if os.name == "nt":
        pytest.skip("POSIX symlink and hard-link semantics")

    regular = tmp_path / "session.json"
    payload = {"session_id": "sess_1", "goal_id": "goal-a", "status": "idle"}
    regular.write_text(json.dumps(payload), encoding="utf-8")
    assert _read_managed_session_json(regular) == payload

    live_link = tmp_path / "live-link.json"
    live_link.symlink_to(regular)
    assert _read_managed_session_json(live_link) is None

    dangling_link = tmp_path / "dangling-link.json"
    dangling_link.symlink_to(tmp_path / "missing.json")
    assert _read_managed_session_json(dangling_link) is None

    subdir = tmp_path / "subdir"
    subdir.mkdir()
    assert _read_managed_session_json(subdir) is None

    alias = tmp_path / "hardlink.json"
    os.link(regular, alias)
    assert _read_managed_session_json(regular) is None
    alias.unlink()
    assert _read_managed_session_json(regular) == payload

    oversized = tmp_path / "oversized.json"
    oversized.write_text(
        json.dumps({"pad": "x" * (_MAX_MANAGED_SESSION_BYTES + 128)}),
        encoding="utf-8",
    )
    assert _read_managed_session_json(oversized) is None

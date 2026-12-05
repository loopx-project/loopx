"""Actual Python -> managed TS -> File readback, without an active Goal."""
from pathlib import Path

import pytest

from loopx.control_plane.coordination.local_authority_shadow_adapter import (
    read_local_authority_shadow,
)


@pytest.mark.parametrize("cursor", [None, "1", "9007199254740993"])
def test_empty_journal_checkpoint_survives_runtime_transport(tmp_path: Path, cursor: str | None) -> None:
    root = tmp_path / "runtime"
    directory = root / "authority-shadow" / "file" / "synthetic-journal"
    directory.mkdir(parents=True)
    identity = directory / "store-identity"
    identity.write_text("file:" + "a" * 32, encoding="ascii")
    before = identity.read_bytes()

    result = read_local_authority_shadow(
        runtime_root=root, goal_id="synthetic-journal", store_kind="legacy_observation",
        scan_after_cursor=cursor, scan_limit=1,
    )

    if cursor is None:
        assert result["status"] == "missing"
        assert result["scan"] == {"transactions": [], "next_cursor": None, "has_more": False}
    else:
        assert result["status"] == "failed"
        assert result["reason_code"] == "scan_cursor_out_of_range"
        assert result["scan"] is None
    assert identity.read_bytes() == before
    assert sorted(path.name for path in directory.iterdir()) == ["store-identity"]


def test_project_todo_resume_planning_pins_request_runtime_revision(monkeypatch) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.todos import resume_planning

    revisions: list[object] = []

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {"schema_version": "todo_resume_planning_v0", "deferred_lanes": {}}

    monkeypatch.setattr(resume_planning, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    result = resume_planning.project_todo_resume_planning({"items": []})
    assert result["schema_version"] == "todo_resume_planning_v0"
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

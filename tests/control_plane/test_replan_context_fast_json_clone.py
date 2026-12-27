"""Regression tests for fast JSON cloning in replan_context_codec and quota hot paths."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from loopx.control_plane.runtime.json_clone import clone_json_value
from loopx.control_plane.runtime.run_index_source import RunIndexSnapshot
from loopx.control_plane.work_items.replan_context_codec import (
    ReplanRunHistory,
    ScopedReplanIndex,
)


def test_scoped_replan_index_and_replan_run_history_clone_preserve_isolation_and_type(
    tmp_path: Path,
) -> None:
    index_path = tmp_path / "index.jsonl"
    revision = (1, 2, 128, 123456789)
    source_record = {
        "goal_id": "goal-a",
        "agent_id": "agent-a",
        "generated_at": "2026-12-20T00:00:00Z",
        "todo_id": "todo_1",
        "classification": "validated_progress",
        "progress_observation": {"summary": "initial", "tags": ["a"]},
        "agent_vision": {"state": "aligned", "vision_patch": {"horizon": "near"}},
        "ignored_extra": {"nested": [1, 2, 3]},
    }
    snapshot = RunIndexSnapshot(
        records=[source_record],
        raw_count=1,
        digest="sha256:" + "0" * 64,
        invalid_count=0,
        undecodable_count=0,
        source_revision=revision,
    )
    scoped = ScopedReplanIndex.from_index(
        "goal-a", "agent-a", index_path, revision, snapshot
    )
    assert scoped is not None
    assert len(scoped.entries) == 1
    assert "ignored_extra" not in scoped.entries[0][1]

    # Mutating source_record must not leak into scoped entries.
    source_record["progress_observation"]["tags"].append("mutated-source")
    assert scoped.entries[0][1]["progress_observation"]["tags"] == ["a"]

    history = ReplanRunHistory(
        {"runs": [{"todo_id": "todo_1", "meta": {"nested": [1]}}]},
        scoped,
    )
    for cloned in (deepcopy(history), clone_json_value(history)):
        assert isinstance(cloned, ReplanRunHistory)
        assert cloned == history
        assert cloned is not history
        assert cloned.scoped_index is not history.scoped_index
        assert cloned.scoped_index == history.scoped_index
        assert cloned.scoped_index.entries[0][1] is not history.scoped_index.entries[0][1]
        cloned["runs"][0]["meta"]["nested"].append(99)
        cloned.scoped_index.entries[0][1]["progress_observation"]["tags"].append("mutated-clone")
        assert history["runs"][0]["meta"]["nested"] == [1]
        assert history.scoped_index.entries[0][1]["progress_observation"]["tags"] == ["a"]

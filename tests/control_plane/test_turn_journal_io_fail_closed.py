"""Fail-closed I/O and path-boundary tests for Python Turn journal storage."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver import journal_store
from loopx.control_plane.turn_driver.journal_store import (
    LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
    find_controller_turn,
    load_turn_journal,
    remember_controller_turn,
    turn_journal_path,
)


@pytest.mark.parametrize(
    "bad_goal_id",
    ["", ".", "..", "../escape", "a/b", "a\\b", "goal\x00x"],
)
def test_turn_journal_path_rejects_non_segment_goal_id(tmp_path: Path, bad_goal_id: str) -> None:
    turn_key = "sha256:" + ("a" * 64)
    with pytest.raises(ValueError, match="single path segment"):
        turn_journal_path(tmp_path, goal_id=bad_goal_id, turn_key=turn_key)


def test_load_turn_journal_fails_closed_on_symlinks_directories_and_oversized_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing.json"
    assert load_turn_journal(missing) is None

    as_dir = tmp_path / "dir.json"
    as_dir.mkdir()
    with pytest.raises((OSError, ValueError)):
        load_turn_journal(as_dir)

    valid_payload = {"schema_version": LOOPX_TURN_JOURNAL_SCHEMA_VERSION, "pad": "x" * 200}
    regular = tmp_path / "journal.json"
    regular.write_text(json.dumps(valid_payload), encoding="utf-8")
    assert load_turn_journal(regular) == valid_payload

    monkeypatch.setattr(journal_store, "MAX_TURN_JOURNAL_BYTES", 64)
    with pytest.raises(ValueError, match="exceeds maximum size"):
        load_turn_journal(regular)
    monkeypatch.undo()

    if os.name == "posix":
        live_link = tmp_path / "live_link.json"
        live_link.symlink_to(regular)
        with pytest.raises(ValueError, match="symlink"):
            load_turn_journal(live_link)

        dangling_link = tmp_path / "dangling_link.json"
        dangling_link.symlink_to(tmp_path / "absent_target.json")
        with pytest.raises(ValueError, match="symlink"):
            load_turn_journal(dangling_link)


def test_controller_turn_locator_fails_closed_on_invalid_ids_symlinks_and_oversized_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex_home = tmp_path / "codex_home"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    turn_key = "sha256:" + ("b" * 64)
    journal_path = turn_journal_path(tmp_path, goal_id="goal-alpha", turn_key=turn_key)
    journal_path.parent.mkdir(parents=True, exist_ok=True)

    with pytest.raises(ValueError, match="non-empty session_id"):
        find_controller_turn("")
    with pytest.raises(ValueError, match="non-empty session_id"):
        remember_controller_turn(
            journal_path, "", goal_id="goal-alpha", agent_id="agent-1", turn_key=turn_key,
        )
    with pytest.raises(ValueError, match="sha256 turn_key"):
        remember_controller_turn(
            journal_path, "sess-1", goal_id="goal-alpha", agent_id="agent-1", turn_key="not-a-sha",
        )

    assert find_controller_turn("sess-1") is None
    remember_controller_turn(
        journal_path, "sess-1", goal_id="goal-alpha", agent_id="agent-1", turn_key=turn_key,
    )
    assert find_controller_turn("sess-1") == {
        "goal_id": "goal-alpha",
        "agent_id": "agent-1",
        "turn_key": turn_key,
    }

    # Oversized locator fails closed explicitly.
    locator = journal_store._controller_turn_locator("sess-1")
    locator.write_text("{" + (" " * 5000) + "}", encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds maximum size"):
        find_controller_turn("sess-1")

    if os.name == "posix":
        locator.unlink()
        outside = tmp_path / "outside_locator.json"
        outside.write_text('{"goal_id":"g","agent_id":"a","turn_key":"t"}\n', encoding="utf-8")
        locator.symlink_to(outside)
        with pytest.raises(ValueError, match="symlink"):
            find_controller_turn("sess-1")
        with pytest.raises(ValueError, match="regular file"):
            remember_controller_turn(
                journal_path, "sess-1", goal_id="goal-alpha", agent_id="agent-1", turn_key=turn_key,
            )
        assert outside.read_text(encoding="utf-8") == '{"goal_id":"g","agent_id":"a","turn_key":"t"}\n'

        locator.unlink()
        dangling = tmp_path / "never_written.json"
        locator.symlink_to(dangling)
        with pytest.raises(ValueError, match="symlink"):
            find_controller_turn("sess-1")
        with pytest.raises(ValueError, match="regular file"):
            remember_controller_turn(
                journal_path, "sess-1", goal_id="goal-alpha", agent_id="agent-1", turn_key=turn_key,
            )
        assert not dangling.exists()

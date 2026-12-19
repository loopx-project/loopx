"""Regression and fail-closed stat-validation tests for supervisor turn-journal summary caching."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from loopx.control_plane.agents import supervisor


def _write_journal(
    turns_dir: Path,
    name: str,
    *,
    goal_id: str,
    agent_id: str,
    status: str = "committed",
    result_kind: str = "validated_progress",
    turn_key: str,
    mtime_ns: int,
) -> Path:
    path = turns_dir / name
    payload = {
        "status": status,
        "result_kind": result_kind,
        "turn_key": turn_key,
        "receipt": {
            "turn_key": turn_key,
            "settlement_effect_id": f"{goal_id}:{agent_id}:{turn_key}",
            "lineage": {"goal_id": goal_id, "agent_id": agent_id, "todo_id": "todo_1"},
        },
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


def test_recent_peer_turn_journal_runs_caches_by_stat_revalidates_mutations_and_skips_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor.clear_turn_journal_summary_cache()
    goal_id = "demo-goal"
    turns_dir = tmp_path / "goals" / goal_id / "turns"
    turns_dir.mkdir(parents=True)

    base_ns = 1_796_000_000_000_000_000
    first = _write_journal(
        turns_dir,
        "t1.json",
        goal_id=goal_id,
        agent_id="worker-a",
        turn_key="sha256:t1",
        mtime_ns=base_ns + 1_000_000,
    )
    _write_journal(
        turns_dir,
        "t2.json",
        goal_id=goal_id,
        agent_id="worker-a",
        status="failed",
        result_kind="host_failure",
        turn_key="sha256:t2",
        mtime_ns=base_ns + 2_000_000,
    )
    outside = tmp_path / "outside.json"
    outside.write_text(first.read_text(encoding="utf-8"), encoding="utf-8")
    (turns_dir / "linked.json").symlink_to(outside)

    parsed_files: list[str] = []
    original_parse = supervisor._parse_turn_journal_summary

    def _counting_parse(path: Path):
        parsed_files.append(path.name)
        return original_parse(path)

    monkeypatch.setattr(supervisor, "_parse_turn_journal_summary", _counting_parse)

    # Include a quota-only peer with zero journals so the full directory is scanned.
    rows1 = supervisor._recent_peer_turn_journal_runs(tmp_path, goal_id, ["worker-a", "quota-peer"])
    assert [row["turn_key"] for row in rows1] == ["sha256:t2", "sha256:t1"]
    assert sorted(parsed_files) == ["t1.json", "t2.json"]  # symlink skipped

    # Second call hits stat-validated cache with zero file parses.
    parsed_files.clear()
    rows2 = supervisor._recent_peer_turn_journal_runs(tmp_path, goal_id, ["worker-a", "quota-peer"])
    assert rows2 == rows1
    assert parsed_files == []

    # Mutating t1.json invalidates its stat key immediately and re-parses only t1.json.
    _write_journal(
        turns_dir,
        "t1.json",
        goal_id=goal_id,
        agent_id="worker-a",
        status="failed",
        result_kind="host_failure",
        turn_key="sha256:t1",
        mtime_ns=base_ns + 3_000_000,
    )
    rows3 = supervisor._recent_peer_turn_journal_runs(tmp_path, goal_id, ["worker-a", "quota-peer"])
    assert [row["turn_key"] for row in rows3] == ["sha256:t1", "sha256:t2"]
    assert rows3[0]["status"] == "failed"
    assert parsed_files == ["t1.json"]

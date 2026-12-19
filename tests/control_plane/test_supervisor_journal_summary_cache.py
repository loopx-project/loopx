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


def test_large_canonical_turn_journal_uses_bounded_head_tail_fast_path_and_falls_back_safely(
    tmp_path: Path,
) -> None:
    supervisor.clear_turn_journal_summary_cache()
    turns_dir = tmp_path / "goals" / "goal-large" / "turns"
    turns_dir.mkdir(parents=True)

    huge_output = (
        "synthetic output prefix\n"
        '  "receipt": {"lineage": {"goal_id": "spoofed", "agent_id": "spoofed"}}\n'
        + ("x" * 32_000)
    )
    terminal_doc = {
        "schema_version": "loopx_turn_journal_v0",
        "turn_key": "sha256:large-terminal",
        "goal_id": "goal-large",
        "status": "committed",
        "host_result": {"stdout": huge_output},
        "result_kind": "validated_progress",
        "receipt": {
            "turn_key": "sha256:large-terminal",
            "settlement_effect_id": "eff-large-1",
            "result_kind": "validated_progress",
            "lineage": {"goal_id": "goal-large", "agent_id": "worker-a"},
        },
    }
    terminal_path = turns_dir / "large-terminal.json"
    terminal_path.write_text(json.dumps(terminal_doc, indent=2) + "\n", encoding="utf-8")
    assert terminal_path.stat().st_size > supervisor._JOURNAL_FAST_PARSE_MIN_BYTES

    stopped_doc = {
        "schema_version": "loopx_turn_journal_v0",
        "turn_key": "sha256:large-stopped",
        "goal_id": "goal-large",
        "status": "stopped",
        "host_result": {"stdout": "y" * 32_000},
        "result_kind": "monitor_quiet_skip",
        "receipt": {
            "turn_key": "sha256:large-stopped",
            "lineage": {"goal_id": "goal-large", "agent_id": "worker-a"},
        },
    }
    stopped_path = turns_dir / "large-stopped.json"
    stopped_path.write_text(json.dumps(stopped_doc, indent=2) + "\n", encoding="utf-8")
    assert stopped_path.stat().st_size > supervisor._JOURNAL_FAST_PARSE_MIN_BYTES

    # Non-canonical minified large JSON must fall back cleanly to full json.loads.
    compact_doc = {
        "schema_version": "loopx_turn_journal_v0",
        "turn_key": "sha256:large-compact",
        "goal_id": "goal-large",
        "status": "failed",
        "result_kind": "host_failure",
        "host_result": {"stdout": "z" * 32_000},
        "receipt": {
            "turn_key": "sha256:large-compact",
            "settlement_effect_id": "eff-compact-2",
            "lineage": {"goal_id": "goal-large", "agent_id": "worker-a"},
        },
    }
    compact_path = turns_dir / "large-compact.json"
    compact_path.write_text(json.dumps(compact_doc, separators=(",", ":")), encoding="utf-8")
    assert compact_path.stat().st_size > supervisor._JOURNAL_FAST_PARSE_MIN_BYTES

    # Large canonical file with result_kind before huge payload (>16 KiB from EOF) falls back safely.
    early_rk_doc = {
        "schema_version": "loopx_turn_journal_v0",
        "turn_key": "sha256:large-early-rk",
        "goal_id": "goal-large",
        "status": "committed",
        "result_kind": "blocked",
        "host_result": {"stdout": "w" * 32_000},
        "receipt": {
            "turn_key": "sha256:large-early-rk",
            "settlement_effect_id": "eff-early-3",
            "lineage": {"goal_id": "goal-large", "agent_id": "worker-a"},
        },
    }
    early_rk_path = turns_dir / "large-early-rk.json"
    early_rk_path.write_text(json.dumps(early_rk_doc, indent=2) + "\n", encoding="utf-8")
    assert early_rk_path.stat().st_size > supervisor._JOURNAL_FAST_PARSE_MIN_BYTES

    # Large failed canonical journal with result_kind / validation_stage placed after receipt.
    trailing_rk_doc = {
        "schema_version": "loopx_turn_journal_v0",
        "turn_key": "sha256:large-failed-trailing",
        "goal_id": "goal-large",
        "status": "failed",
        "host_result": {"stdout": "v" * 32_000},
        "receipt": {
            "turn_key": "sha256:large-failed-trailing",
            "settlement_effect_id": "eff-failed-4",
            "lineage": {"goal_id": "goal-large", "agent_id": "worker-a"},
        },
        "result_kind": "validation_failed",
        "validation_stage": "host_result_contract",
    }
    trailing_rk_path = turns_dir / "large-failed-trailing.json"
    trailing_rk_path.write_text(json.dumps(trailing_rk_doc, indent=2) + "\n", encoding="utf-8")
    assert trailing_rk_path.stat().st_size > supervisor._JOURNAL_FAST_PARSE_MIN_BYTES

    for fast_path in (terminal_path, stopped_path, trailing_rk_path):
        with fast_path.open("rb") as fh:
            assert (
                supervisor._try_parse_large_canonical_journal(fh, fast_path.stat().st_size)
                is not supervisor._FAST_PARSE_FALLBACK
            )
    for fallback_path in (compact_path, early_rk_path):
        with fallback_path.open("rb") as fh:
            assert (
                supervisor._try_parse_large_canonical_journal(fh, fallback_path.stat().st_size)
                is supervisor._FAST_PARSE_FALLBACK
            )

    assert supervisor._parse_turn_journal_summary(terminal_path) == {
        "goal_id": "goal-large",
        "agent_id": "worker-a",
        "status": "committed",
        "result_kind": "validated_progress",
        "turn_key": "sha256:large-terminal",
        "settlement_effect_id": "eff-large-1",
    }
    assert supervisor._parse_turn_journal_summary(stopped_path) is None
    assert supervisor._parse_turn_journal_summary(compact_path) == {
        "goal_id": "goal-large",
        "agent_id": "worker-a",
        "status": "failed",
        "result_kind": "host_failure",
        "turn_key": "sha256:large-compact",
        "settlement_effect_id": "eff-compact-2",
    }
    assert supervisor._parse_turn_journal_summary(early_rk_path) == {
        "goal_id": "goal-large",
        "agent_id": "worker-a",
        "status": "committed",
        "result_kind": "blocked",
        "turn_key": "sha256:large-early-rk",
        "settlement_effect_id": "eff-early-3",
    }
    assert supervisor._parse_turn_journal_summary(trailing_rk_path) == {
        "goal_id": "goal-large",
        "agent_id": "worker-a",
        "status": "failed",
        "result_kind": "validation_failed",
        "turn_key": "sha256:large-failed-trailing",
        "settlement_effect_id": "eff-failed-4",
    }

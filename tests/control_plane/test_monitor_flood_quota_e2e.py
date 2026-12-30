"""End-to-end File and SQLite CLI tests: quiet monitor poll floods never evict periodic replan (#11955)."""
from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from tests.control_plane.canonical_authority_fixture import (
    managed_module_sqlite_runtime,
)
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    TODO_ID,
    _classification_count,
    _initialize_fixture_authority,
    _initialize_git_checkout,
    _run_cli,
    _write_fixture,
)


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    with managed_module_sqlite_runtime(tmp_path_factory, "monitor-flood-quota-e2e-runtime"):
        yield


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_quiet_monitor_poll_flood_does_not_evict_periodic_review_or_spend_quota(
    tmp_path: Path, provider: str
) -> None:
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_git_checkout(project)
    data = json.loads(registry.read_text())
    data["goals"][0]["quota"]["allowed_slots"] = 20
    registry.write_text(json.dumps(data))
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="soft_claim")

    def cli(*args: str) -> tuple[int, dict[str, Any]]:
        return _run_cli(registry, runtime, *args, cwd=project)

    rc, configured = cli(
        "configure-goal",
        "--goal-id",
        GOAL_ID,
        "--execution-replan-after-turns",
        "2",
        "--execute",
    )
    assert rc == 0, configured

    # Create a watch_only monitor that polls repeatedly with no material change.
    rc, added = cli(
        "todo",
        "add",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        "--claimed-by",
        AGENT_ID,
        "--text",
        "Watch external release feed",
        "--task-class",
        "continuous_monitor",
        "--action-kind",
        "monitor",
        "--target-key",
        "external-release-watch",
        "--cadence",
        "30m",
        "--next-due-at",
        "2026-01-01T00:00:00Z",
        "--watch-only",
    )
    assert rc == 0, added
    monitor_id = added["todo_id"]

    # Settle 2 effective work turns on TODO_ID (meets periodic_threshold=2).
    for turn_id in ("work-1", "work-2"):
        binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", turn_id)
        rc, guard = cli("quota", "should-run", "--codex-app", *binding)
        assert rc == 0 and guard["normal_delivery_allowed"], guard
        rc, res = cli(
            "refresh-state",
            *binding,
            "--classification",
            "validated_progress",
            "--delivery-batch-scale",
            "implementation",
            "--delivery-outcome",
            "outcome_progress",
            "--delivery-boundary",
            "in_flight_continuation",
            "--no-global-sync",
            "--suppress-external-sinks",
            "--settle-turn",
            "--settlement-receipt",
        )
        assert rc == 0, res
    assert _classification_count(runtime, "quota_slot_spent") == 2

    # Interleave 20 quiet unchanged watch_only monitor polls (exceeds AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK=18).
    # Unchanged polls must spend zero quota and must NOT evict the 2 work turns from periodic replan detection.
    index_path = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    base_time = datetime.now(timezone.utc) + timedelta(minutes=1)
    poll_rows = [
        json.dumps(
            {
                "goal_id": GOAL_ID,
                "agent_id": AGENT_ID,
                "todo_id": monitor_id,
                "turn_instance_id": f"watch-poll-{idx}",
                "classification": "quota_monitor_poll",
                "generated_at": (base_time + timedelta(seconds=idx)).isoformat(),
                "health_check": "monitor observed without material transition",
                "monitor_event": {
                    "agent_id": AGENT_ID,
                    "todo_id": monitor_id,
                    "target_key": "external-release-watch",
                    "monitor_mode": "due_monitor_observed_without_material_transition",
                    "material_change": False,
                },
            }
        )
        for idx in range(20)
    ]
    with index_path.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(poll_rows) + "\n")

    assert _classification_count(runtime, "quota_slot_spent") == 2

    # quota should-run MUST still detect periodic_review_due for the 2 work turns behind the 20 quiet polls.
    rc, guard = cli(
        "quota",
        "should-run",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--dry-run",
    )
    assert rc == 0, guard
    obligation = guard.get("autonomous_replan_obligation")
    assert obligation is not None, "20 unchanged watch_only polls must not evict periodic_review_due"
    assert obligation["triggers"][0]["kind"] == "periodic_review_due"
    assert obligation["triggers"][0]["run_count"] == 2
    assert obligation["triggers"][0].get("single_todo_id") == TODO_ID

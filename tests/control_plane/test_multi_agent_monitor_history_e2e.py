"""Multi-agent peer traffic must not starve overdue monitors or break monitor backoff."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority
from loopx.control_plane.coordination.authority_source_capture import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.testing.canary_harness import (
    run_json_cli,
    write_fixture_registry,
)
from loopx.history import append_run_index_record
from loopx.todos import add_goal_todo


GOAL_ID = "multi-agent-history-fixture"
AGENT_ID = "agent-primary"
PEERS = ["peer-1", "peer-2", "peer-3", "peer-4", "peer-5", "peer-6"]


def _write_multi_agent_fixture(tmp_path: Path, *, provider: str) -> tuple[Path, Path, Path]:
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    state = project / ".codex" / "goals" / GOAL_ID / "ACTIVE_GOAL_STATE.md"
    registry = project / ".loopx" / "registry.json"
    state.parent.mkdir(parents=True)
    state.write_text(
        "---\nstatus: active\n---\n\n# Active Goal State\n\n## Agent Todo\n",
        encoding="utf-8",
    )
    write_fixture_registry(
        project=project,
        runtime_root=runtime,
        registry_path=registry,
        goal_id=GOAL_ID,
        domain="loopx-platform",
        adapter_kind="harness_self_improvement",
        registered_agents=[AGENT_ID, *PEERS],
        quota_allowed_slots=12,
    )
    initialize_canonical_authority(
        runtime,
        GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=GOAL_ID,
            todos=[],
            handoff_mode="soft_claim",
        ),
        state_path=state,
        provider=provider,
    )
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    index.parent.mkdir(parents=True, exist_ok=True)
    return registry, runtime, index


def _peer_traffic_rows(count_turns: int = 6) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for idx in range(count_turns):
        peer = PEERS[idx % len(PEERS)]
        ts_base = f"2026-08-21T10:{10 + idx:02d}"
        rows.extend([
            {
                "generated_at": f"{ts_base}:01Z",
                "goal_id": GOAL_ID,
                "agent_id": peer,
                "todo_id": f"todo_peer_{idx}",
                "classification": "validated_progress",
                "delivery_outcome": "outcome_progress",
                "summary": f"Peer {peer} finished bounded work.",
            },
            {
                "generated_at": f"{ts_base}:02Z",
                "goal_id": GOAL_ID,
                "agent_id": peer,
                "todo_id": f"todo_peer_{idx}",
                "classification": "quota_slot_spent",
            },
            {
                "generated_at": f"{ts_base}:03Z",
                "goal_id": GOAL_ID,
                "agent_id": peer,
                "classification": "quota_scheduler_ack",
            },
        ])
    return rows


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(("history", "flat"), [
    ("overdue", True),
    ("already_checked", True), ("already_checked", False),
    ("backoff", True), ("backoff", False),
])
def test_monitor_selection_behind_peer_traffic(
    tmp_path: Path, provider: str, history: str, flat: bool,
) -> None:
    registry, runtime, index = _write_multi_agent_fixture(tmp_path, provider=provider)
    work = add_goal_todo(
        registry_path=registry, goal_id=GOAL_ID, role="agent", claimed_by=AGENT_ID,
        text="[P1] Advance the primary milestone.", task_class="advancement_task",
    )
    priority = "P1" if history == "backoff" else "P2"
    monitor = add_goal_todo(
        registry_path=registry, goal_id=GOAL_ID, role="agent", claimed_by=AGENT_ID,
        text=f"[{priority}] Poll the recurring source.", task_class="continuous_monitor",
        monitor_metadata={
            "target_key": "public:dependency", "cadence": "1h",
            "next_due_at": "2000-01-01T00:00:00Z", "expires_at": "2099-01-01T00:00:00Z",
        },
    )
    delivery = {
        "generated_at": "2026-08-21T10:00:00Z", "goal_id": GOAL_ID, "agent_id": AGENT_ID,
        "todo_id": work["todo_id"], "turn_instance_id": "turn-previous",
        "classification": "validated_progress", "delivery_outcome": "outcome_progress",
    }

    def poll(time: str) -> dict[str, Any]:
        mode = "due_monitor_observed_without_material_transition"
        identity = {"todo_id": monitor["todo_id"], "target_key": "public:dependency"}
        # The production TS index carries the mode under monitor_target,
        # with no monitor_event and no explicit false material_change.
        fields = {**identity, "monitor_target": {"target_id": "dependency", "monitor_mode": mode}} if flat else {
            "monitor_event": {**identity, "monitor_mode": mode, "material_change": False},
        }
        return {
            "generated_at": f"2026-08-21T{time}:00Z", "goal_id": GOAL_ID, "agent_id": AGENT_ID,
            "classification": "quota_monitor_poll", **fields,
        }

    local = [delivery]
    if history == "backoff":
        local.extend([poll("10:01"), poll("10:02")])
    elif history == "already_checked":
        local.insert(0, poll("09:55"))
    for record in [*local, *_peer_traffic_rows()]:
        append_run_index_record(index, record)
    original = index.read_bytes()
    guard = run_json_cli(
        "quota", "should-run", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--turn-instance-id", "turn-multi-agent-selection",
        "--available-capability", "network", "--available-capability", "external_evidence_poll",
        registry_path=registry, runtime_root=runtime,
    )
    assert index.read_bytes() == original
    expected = monitor if history == "overdue" else work
    assert guard["selected_todo"]["todo_id"] == expected["todo_id"]
    reasons = guard["work_lane_contract"]["reason_codes"]
    assert ("overdue_monitor_turn" in reasons) == (history == "overdue")
    if history == "backoff":
        assert guard["monitor_debt_arbitration"]["active"] is True
        assert guard["monitor_debt_arbitration"]["consecutive_unchanged_monitor_turns"] == 2
        assert "monitor_attempt_already_recorded" in reasons
        assert "monitor_debt_backoff" in reasons

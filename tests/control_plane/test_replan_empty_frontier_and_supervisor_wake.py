"""Regression tests for empty-frontier replan rejection and bounded supervisor peer alerts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from canonical_authority_fixture import initialize_canonical_source_fixture

from loopx.control_plane.agents.supervisor import (
    MAX_SUPERVISED_PEER_ALERTS,
    SUPERVISED_PEER_ALERTS_SCHEMA_VERSION,
    project_supervised_peer_alerts,
)
from loopx.control_plane.status.autonomous_replan_projection import (
    AUTONOMOUS_REPLAN_PERIODIC_RUN_THRESHOLD,
)
from loopx.control_plane.work_items.progress_observation import (
    build_replan_action_packet,
)
from loopx.control_plane.work_items.semantic_replan_writeback import (
    qualify_replan_writeback,
)
from loopx.quota import build_quota_should_run
from loopx.status import collect_status

GOAL_ID = "replan-supervisor-wake-fixture"
SUPERVISOR_ID = "codex-supervisor-a"
PEER_ID = "codex-worker-b"


def _periodic_runs(agent_id: str) -> list[dict[str, Any]]:
    return [
        {
            "goal_id": GOAL_ID,
            "agent_id": agent_id,
            "classification": "bounded_progress",
            "delivery_outcome": "outcome_progress",
            "generated_at": f"2026-12-11T10:{index:02d}:00+00:00",
        }
        for index in range(AUTONOMOUS_REPLAN_PERIODIC_RUN_THRESHOLD, 0, -1)
    ]


def _stride_decision(obligation: dict[str, Any]) -> dict[str, Any]:
    packet = build_replan_action_packet(obligation, goal_id=GOAL_ID, agent_id=SUPERVISOR_ID)
    return dict(packet["stride_control"]["minimal_example"])


def test_watch_only_empty_advancement_frontier_rejects_prose_only_replan() -> None:
    watch_only_state = f"""\
## Agent Todo

- [ ] [P2] Quietly watch open upstream reviews.
  <!-- loopx:todo todo_id=todo_watch_only status=open task_class=continuous_monitor action_kind=monitor watch_only=true cadence=30m next_due_at=2099-01-01T00%3A00%3A00Z claimed_by={SUPERVISOR_ID} -->
"""
    runs = _periodic_runs(SUPERVISOR_ID)
    obligation, _ = qualify_replan_writeback(
        newest_first_runs=runs,
        state_text=watch_only_state,
        agent_id=SUPERVISOR_ID,
        goal_id=GOAL_ID,
    )
    assert obligation is not None
    vision_prose_only = {
        "vision_patch": {"acceptance_summary": "Monitor remains quiet."},
        "path_delta": {"outcome": "no_change", "evidence_refs": ["evidence:monitor-poll"]},
        "todo_delta": [],
        "stride_decision": _stride_decision(obligation),
    }
    _, rejected = qualify_replan_writeback(
        newest_first_runs=runs,
        state_text=watch_only_state,
        agent_id=SUPERVISOR_ID,
        goal_id=GOAL_ID,
        agent_vision=vision_prose_only,
    )
    assert rejected is not None
    assert rejected["accepted"] is False
    assert rejected["reason_code"] == "replan_empty_frontier_requires_actionable_transition"

    for delta in ("retain:todo_watch_only", "resume:todo_watch_only", "create:todo_missing"):
        _, claimed = qualify_replan_writeback(
            newest_first_runs=runs, state_text=watch_only_state,
            agent_id=SUPERVISOR_ID, goal_id=GOAL_ID,
            agent_vision={**vision_prose_only, "todo_delta": [delta]},
        )
        assert claimed is not None and not claimed["accepted"], (delta, claimed)
        assert claimed["reason_code"] == "replan_empty_frontier_requires_actionable_transition"

    with_runnable_state = watch_only_state + f"""\
- [ ] [P1] Deliver next bounded engineering slice.
  <!-- loopx:todo todo_id=todo_adv_1 status=open task_class=advancement_task action_kind=implement claimed_by={SUPERVISOR_ID} -->
"""
    _, accepted = qualify_replan_writeback(
        newest_first_runs=runs,
        state_text=with_runnable_state,
        agent_id=SUPERVISOR_ID,
        goal_id=GOAL_ID,
        agent_vision=vision_prose_only,
    )
    assert accepted is not None
    assert accepted["accepted"] is True
    assert accepted["satisfying_outcomes"] == ["fresh_vision_path_outcome"]


def test_authoritative_zero_todo_frontier_also_rejects_prose_only_replan() -> None:
    empty_section_state = "# Active Goal State\n\n## Agent Todo\n"
    runs = _periodic_runs(SUPERVISOR_ID)
    obligation, _ = qualify_replan_writeback(
        newest_first_runs=runs,
        state_text=empty_section_state,
        agent_id=SUPERVISOR_ID,
        goal_id=GOAL_ID,
    )
    assert obligation is not None
    vision_prose_only = {
        "vision_patch": {"acceptance_summary": "No todos remain open."},
        "path_delta": {"outcome": "no_change", "evidence_refs": ["evidence:zero-todo"]},
        "todo_delta": [],
        "stride_decision": _stride_decision(obligation),
    }
    _, rejected_section = qualify_replan_writeback(
        newest_first_runs=runs,
        state_text=empty_section_state,
        agent_id=SUPERVISOR_ID,
        goal_id=GOAL_ID,
        agent_vision=vision_prose_only,
    )
    assert rejected_section is not None
    assert rejected_section["accepted"] is False
    assert rejected_section["reason_code"] == "replan_empty_frontier_requires_actionable_transition"

    _, rejected_canonical_empty = qualify_replan_writeback(
        newest_first_runs=runs,
        state_text="# Active Goal State\n",
        agent_id=SUPERVISOR_ID,
        goal_id=GOAL_ID,
        todo_fields={
            "user_todos": {"open_count": 0, "total_count": 0, "items": []},
            "agent_todos": {"open_count": 0, "total_count": 0, "items": []},
        },
        agent_vision=vision_prose_only,
    )
    assert rejected_canonical_empty is not None
    assert rejected_canonical_empty["accepted"] is False
    assert rejected_canonical_empty["reason_code"] == "replan_empty_frontier_requires_actionable_transition"


def test_supervisor_peer_alerts_wake_quiet_monitor_and_stay_o1_bounded(tmp_path: Path) -> None:
    project = tmp_path / "project"
    runtime_root = tmp_path / "runtime"
    state_file = project / ".codex" / "goals" / GOAL_ID / "ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        f"""\
---
status: active-read-only
owner_mode: goal
objective: "Verify bounded supervisor peer-health wake."
updated_at: 2026-12-11T00:00:00+00:00
---

# Active Goal State

## Objective

Verify bounded supervisor peer-health wake.

## Next Action

- Monitor open reviews quietly until material transition.

## Agent Todo

- [ ] [P2] Quietly watch open upstream reviews.
  <!-- loopx:todo todo_id=todo_watch_only status=open task_class=continuous_monitor action_kind=monitor target_key=watch-open-reviews watch_only=true cadence=30m next_due_at=2099-01-01T00%3A00%3A00Z claimed_by={SUPERVISOR_ID} -->
""",
        encoding="utf-8",
    )
    registry_path = project / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    goal_entry = {
        "id": GOAL_ID,
        "domain": GOAL_ID,
        "status": "active-read-only",
        "repo": str(project),
        "state_file": f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md",
        "adapter": {
            "kind": "read_only_project_map_v0",
            "status": "connected-read-only",
        },
        "coordination": {
            "registered_agents": [SUPERVISOR_ID, PEER_ID],
            "agent_model": "peer_v1",
            "supervisor": {
                "enabled": True,
                "agent_id": SUPERVISOR_ID,
                "supervised_agents": [PEER_ID],
            },
        },
        "authority_sources": [],
        "quota": {
            "compute": 1.0,
            "window_hours": 24,
            "allowed_slots": 4,
        },
    }
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "updated_at": "2026-12-11T00:00:00+00:00",
                "common_runtime_root": str(runtime_root),
                "goals": [goal_entry],
            }
        ),
        encoding="utf-8",
    )
    initialize_canonical_source_fixture(runtime_root, GOAL_ID, state_path=state_file, provider="sqlite")

    status_payload = collect_status(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        limit=20,
        goal_id=GOAL_ID,
    )
    quiet_decision = build_quota_should_run(
        status_payload, goal_id=GOAL_ID, agent_id=SUPERVISOR_ID
    )
    assert quiet_decision["should_run"] is False
    assert quiet_decision["effective_action"] == "monitor_quiet_skip"
    assert quiet_decision["execution_obligation"]["must_attempt_work"] is False
    assert quiet_decision["interaction_contract"]["agent_channel"]["must_attempt"] is False
    assert "supervised_peer_alerts" not in quiet_decision

    # A successful peer writeback whose free-form classification mentions "writeback_failed"
    # must NOT wake the supervisor out of monitor_quiet_skip.
    recovered_status = json.loads(json.dumps(status_payload))
    recovered_status["run_history"]["goals"][0]["latest_runs"] = [
        {
            "agent_id": PEER_ID,
            "classification": "recovered_from_writeback_failed",
            "delivery_outcome": "outcome_progress",
        },
    ]
    still_quiet = build_quota_should_run(
        recovered_status, goal_id=GOAL_ID, agent_id=SUPERVISOR_ID
    )
    assert still_quiet["should_run"] is False
    assert still_quiet["effective_action"] == "monitor_quiet_skip"
    assert "supervised_peer_alerts" not in still_quiet

    degraded_status = json.loads(json.dumps(status_payload))
    degraded_status["run_history"]["goals"][0]["latest_runs"] = [
        {"agent_id": PEER_ID, "classification": "quota_slot_spent"},
        {"agent_id": PEER_ID, "status": "failed", "result_kind": "host_failure"},
        {"agent_id": PEER_ID, "status": "failed", "result_kind": "host_failure"},
    ]
    wake_decision = build_quota_should_run(
        degraded_status, goal_id=GOAL_ID, agent_id=SUPERVISOR_ID
    )
    assert wake_decision["should_run"] is True
    assert wake_decision["effective_action"] == "normal_run"
    assert wake_decision["execution_obligation"]["must_attempt_work"] is True
    assert wake_decision["execution_obligation"]["contract_obligation"] == "attempt_due_monitor"
    assert wake_decision["work_lane_contract"]["must_attempt_work"] is True
    assert wake_decision["work_lane_contract"]["obligation"] == "attempt_due_monitor"
    assert wake_decision["interaction_contract"]["agent_channel"]["must_attempt"] is True
    alerts = wake_decision.get("supervised_peer_alerts")
    assert isinstance(alerts, dict)
    assert alerts["schema_version"] == SUPERVISED_PEER_ALERTS_SCHEMA_VERSION
    assert alerts["alert_count"] == 1
    assert alerts["alerts"][0]["agent_id"] == PEER_ID
    assert alerts["alerts"][0]["reason_code"] == "peer_consecutive_failures"

    fifty_peers = [f"peer-{index:02d}" for index in range(1, 51)]
    large_goal = {
        "id": GOAL_ID,
        "coordination": {
            "registered_agents": [SUPERVISOR_ID, *fifty_peers],
            "supervisor": {
                "enabled": True,
                "agent_id": SUPERVISOR_ID,
                "supervised_agents": fifty_peers,
            },
        },
    }
    large_runs = [
        {"agent_id": peer_id, "status": "failed", "result_kind": "writeback_failed"}
        for peer_id in fifty_peers
    ]
    bounded = project_supervised_peer_alerts(
        goal=large_goal,
        current_agent_id=SUPERVISOR_ID,
        status_payload={},
        latest_runs=large_runs,
    )
    assert bounded is not None
    assert bounded["alert_count"] == 50
    assert len(bounded["alerts"]) == MAX_SUPERVISED_PEER_ALERTS
    assert bounded["truncated_count"] == 50 - MAX_SUPERVISED_PEER_ALERTS
    assert len(json.dumps(bounded, separators=(",", ":"))) < 400


def test_supervisor_peer_alerts_truncate_stale_turn_journal_after_newer_recovery_and_rewake_on_new_failure(
    tmp_path: Path,
) -> None:
    import os
    from datetime import UTC, datetime, timedelta
    from loopx.control_plane.agents.supervisor import project_supervised_peer_alerts

    turns_dir = tmp_path / "goals" / GOAL_ID / "turns"
    turns_dir.mkdir(parents=True)
    t_fail_1 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    t_recover = t_fail_1 + timedelta(minutes=5)
    t_fail_2 = t_fail_1 + timedelta(minutes=10)

    j1 = turns_dir / "turn-fail-1.json"
    j1.write_text(
        json.dumps({
            "turn_key": "sha256:" + "1" * 64,
            "status": "failed",
            "result_kind": "writeback_failed",
            "receipt": {"lineage": {"goal_id": GOAL_ID, "agent_id": PEER_ID, "todo_id": "todo_1"}},
        }),
        encoding="utf-8",
    )
    os.utime(j1, (t_fail_1.timestamp(), t_fail_1.timestamp()))

    goal = {
        "id": GOAL_ID,
        "coordination": {
            "registered_agents": [SUPERVISOR_ID, PEER_ID],
            "supervisor": {
                "enabled": True,
                "agent_id": SUPERVISOR_ID,
                "supervised_agents": [PEER_ID],
            },
        },
    }
    status_payload = {"runtime_root": str(tmp_path)}

    # A busy unrelated agent and a busy supervised sibling must not evict
    # this peer's failure before its own later recovery.
    sibling = "peer-sibling"
    goal["coordination"]["registered_agents"].extend([sibling, "unrelated"])
    goal["coordination"]["supervisor"]["supervised_agents"].append(sibling)
    for agent_id in (sibling, "unrelated"):
        for idx in range(13):
            other = turns_dir / f"{agent_id}-{idx}.json"
            other.write_text(json.dumps({
                "status": "committed",
                "receipt": {"lineage": {"goal_id": GOAL_ID, "agent_id": agent_id}},
            }), encoding="utf-8")
            at = t_fail_1.timestamp() + 1 + idx
            os.utime(other, (at, at))

    for status, goal_id in (("in_progress", GOAL_ID), ("stopped", GOAL_ID), ("committed", "other-goal")):
        other = turns_dir / f"ignored-{status}.json"
        other.write_text(json.dumps({
            "status": status, "receipt": {"lineage": {"goal_id": goal_id, "agent_id": PEER_ID}},
        }), encoding="utf-8")
    assert project_supervised_peer_alerts(
        goal=goal, current_agent_id=sibling, status_payload=status_payload, latest_runs=[],
    ) is None

    # Before recovery, writeback_failed Turn journal wakes supervisor.
    woken = project_supervised_peer_alerts(
        goal=goal, current_agent_id=SUPERVISOR_ID, status_payload=status_payload, latest_runs=[],
    )
    assert woken is not None and woken["alerts"][0]["reason_code"] == "peer_writeback_rejected"

    # Newer durable outcome_progress recovery truncates older failed Turn journal -> quiet.
    recovered_runs = [{
        "agent_id": PEER_ID,
        "classification": "bounded_progress",
        "delivery_outcome": "outcome_progress",
        "generated_at": t_recover.isoformat().replace("+00:00", "Z"),
    }]
    quiet = project_supervised_peer_alerts(
        goal=goal, current_agent_id=SUPERVISOR_ID, status_payload=status_payload, latest_runs=recovered_runs,
    )
    assert quiet is None

    # Subsequent newer Turn journal failure after recovery re-wakes supervisor with consecutive_failures=1.
    j2 = turns_dir / "turn-fail-2.json"
    j2.write_text(
        json.dumps({
            "turn_key": "sha256:" + "2" * 64,
            "status": "failed",
            "result_kind": "writeback_failed",
            "receipt": {"lineage": {"goal_id": GOAL_ID, "agent_id": PEER_ID, "todo_id": "todo_2"}},
        }),
        encoding="utf-8",
    )
    os.utime(j2, (t_fail_2.timestamp(), t_fail_2.timestamp()))
    rewoken = project_supervised_peer_alerts(
        goal=goal, current_agent_id=SUPERVISOR_ID, status_payload=status_payload, latest_runs=recovered_runs,
    )
    assert rewoken is not None
    assert rewoken["alerts"] == [
        {"agent_id": PEER_ID, "reason_code": "peer_writeback_rejected", "consecutive_failures": 1}
    ]


def test_supervisor_peer_alerts_clear_on_healthy_stopped_wait_and_ignore_degraded_waits(
    tmp_path: Path,
) -> None:
    import os
    from datetime import UTC, datetime, timedelta
    from loopx.control_plane.agents.supervisor import project_supervised_peer_alerts
    from loopx.control_plane.turn_driver.transaction import LOOPX_TURN_RESULT_SCHEMA_VERSION

    turns_dir = tmp_path / "goals" / GOAL_ID / "turns"
    turns_dir.mkdir(parents=True)
    base_ts = datetime(2026, 12, 26, 10, 0, 0, tzinfo=UTC)

    goal = {
        "id": GOAL_ID,
        "coordination": {
            "registered_agents": [SUPERVISOR_ID, PEER_ID],
            "supervisor": {
                "enabled": True,
                "agent_id": SUPERVISOR_ID,
                "supervised_agents": [PEER_ID],
            },
        },
    }
    status_payload = {"runtime_root": str(tmp_path)}

    def write_turn(name: str, payload: dict[str, object], offset_minutes: int) -> None:
        path = turns_dir / f"{name}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        ts = (base_ts + timedelta(minutes=offset_minutes)).timestamp()
        os.utime(path, (ts, ts))

    def receipt_for(turn_key: str, *, ok: bool = True) -> dict[str, object]:
        return {
            "ok": ok,
            "turn_key": turn_key,
            "lineage": {"goal_id": GOAL_ID, "agent_id": PEER_ID, "todo_id": "todo_monitor"},
        }

    for idx, offset in enumerate((0, 60), start=1):
        key = f"sha256:{str(idx) * 64}"
        write_turn(
            f"fail-{idx}",
            {
                "turn_key": key,
                "status": "failed",
                "result_kind": "validation_failed",
                "receipt": receipt_for(key),
            },
            offset,
        )

    woken = project_supervised_peer_alerts(
        goal=goal, current_agent_id=SUPERVISOR_ID, status_payload=status_payload, latest_runs=[],
    )
    assert woken is not None and woken["alerts"] == [
        {"agent_id": PEER_ID, "reason_code": "peer_consecutive_failures", "consecutive_failures": 2}
    ]

    degraded_cases = [
        ("missing-evidence", "wait", True, {"classification": "missing_host_execution_evidence"}),
        ("no-typed", "wait", True, {"classification": "no_typed_host_result"}),
        ("report-not-admitted", "wait", True, {"classification": "report_replan_not_admitted", "summary": "hold"}),
        ("context-unreadable", "wait", True, {"classification": "manager_context_unreadable", "summary": "hold"}),
        ("iteration-failed", "iteration_failed", True, {"summary": "stopped"}),
        ("receipt-not-ok", "wait", False, {"summary": "healthy wait prose"}),
    ]
    for idx, (label, kind, rec_ok, host_extra) in enumerate(degraded_cases, start=1):
        key = f"sha256:{chr(ord('a') + idx) * 64}"
        write_turn(
            f"degraded-{label}",
            {
                "turn_key": key,
                "status": "stopped",
                "result_kind": kind,
                "receipt": receipt_for(key, ok=rec_ok),
                "host_result": {
                    "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
                    "turn_key": key,
                    "result_kind": kind,
                    **host_extra,
                },
            },
            90 + idx,
        )

    still_woken = project_supervised_peer_alerts(
        goal=goal, current_agent_id=SUPERVISOR_ID, status_payload=status_payload, latest_runs=[],
    )
    assert still_woken is not None and still_woken["alerts"] == [
        {"agent_id": PEER_ID, "reason_code": "peer_consecutive_failures", "consecutive_failures": 2}
    ]

    healthy_key = "sha256:" + "9" * 64
    write_turn(
        "healthy-wait",
        {
            "turn_key": healthy_key,
            "status": "stopped",
            "result_kind": "wait",
            "receipt": receipt_for(healthy_key, ok=True),
            "host_result": {
                "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
                "turn_key": healthy_key,
                "result_kind": "wait",
                "summary": "Monitor tick completed with no new alerts.",
            },
        },
        120,
    )
    assert project_supervised_peer_alerts(
        goal=goal, current_agent_id=SUPERVISOR_ID, status_payload=status_payload, latest_runs=[],
    ) is None

    # One newer failure after a healthy wait must not stitch onto pre-wait historical failures.
    later_fail_key = "sha256:" + "8" * 64
    write_turn(
        "fail-3",
        {
            "turn_key": later_fail_key,
            "status": "failed",
            "result_kind": "validation_failed",
            "receipt": receipt_for(later_fail_key),
        },
        150,
    )
    assert project_supervised_peer_alerts(
        goal=goal, current_agent_id=SUPERVISOR_ID, status_payload=status_payload, latest_runs=[],
    ) is None


def test_supervisor_peer_alert_wake_projects_intervention_primary_action_and_preserves_peer_ownership(
    tmp_path: Path,
) -> None:
    """When woken solely by a failed peer, interaction_contract primary_action must name the peer alert, not the peer's claimed P0."""
    import io
    from contextlib import redirect_stdout
    from loopx.cli import main as cli_main

    proj = tmp_path / "proj"
    proj.mkdir(parents=True)
    reg = tmp_path / "registry.json"
    rt = tmp_path / "runtime"
    rt.mkdir(parents=True)
    base = ["--format", "json", "--registry", str(reg), "--runtime-root", str(rt)]

    def run_cli(*args: str):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main([*base, *args])
        return rc, json.loads(buf.getvalue())

    assert run_cli("connect", "--goal-id", GOAL_ID, "--project", str(proj), "--objective", "Test")[0] == 0
    for aid in ("codex-supervisor-a", "codex-fixture", "codex-quiet"):
        assert run_cli("register-agent", "--goal-id", GOAL_ID, "--agent-id", aid, "--execute")[0] == 0
    # Configure supervisor relationship in registry.
    reg_doc = json.loads(reg.read_text(encoding="utf-8"))
    reg_doc["goals"][0]["coordination"]["supervisor"] = {
        "agent_id": "codex-supervisor-a",
        "supervised_agents": ["codex-fixture", "codex-quiet"],
    }
    reg.write_text(json.dumps(reg_doc, indent=2), encoding="utf-8")

    # Supervisor holds only a future-due 2099 monitor; peer holds a claimed P0 advancement Todo.
    rc, mon = run_cli(
        "todo", "add", "--goal-id", GOAL_ID, "--role", "agent", "--priority", "P2",
        "--task-class", "continuous_monitor", "--action-kind", "monitor",
        "--target-key", "watch-quiet-fleet", "--watch-only",
        "--claimed-by", "codex-supervisor-a",
        "--next-due-at", "2099-01-01T00:00:00Z", "--cadence", "30m",
        "--text", "Watch quiet fleet", "--execute",
    )
    assert rc == 0, mon
    rc, peer_p0 = run_cli(
        "todo", "add", "--goal-id", GOAL_ID, "--role", "agent", "--priority", "P0",
        "--task-class", "advancement_task", "--claimed-by", "codex-fixture",
        "--text", "Advance one public fixture.", "--execute",
    )
    assert rc == 0, peer_p0

    # Record a real writeback_failed Turn journal for codex-fixture.
    turns_dir = rt / "goals" / GOAL_ID / "turns"
    turns_dir.mkdir(parents=True, exist_ok=True)
    (turns_dir / "peer-fail.json").write_text(
        json.dumps({
            "turn_key": "sha256:" + "a" * 64,
            "status": "failed",
            "result_kind": "writeback_failed",
            "receipt": {"lineage": {"goal_id": GOAL_ID, "agent_id": "codex-fixture", "todo_id": peer_p0["todo_id"]}},
        }),
        encoding="utf-8",
    )

    rc, wake = run_cli(
        "quota", "should-run", "--goal-id", GOAL_ID, "--agent-id", "codex-supervisor-a",
        "--context-delivery", "off",
    )
    assert rc == 0, wake
    assert wake["decision"] == "run" and wake["effective_action"] == "normal_run"
    lane = wake["work_lane_contract"]
    assert lane["must_attempt_work"] is True
    assert "supervised_peer_health_alert" in (lane.get("reason_codes") or [])
    assert not lane.get("selected_todo_id")

    primary_action = (wake.get("interaction_contract") or {}).get("agent_channel", {}).get("primary_action") or ""
    assert "supervised peer health alert" in primary_action
    assert "codex-fixture" in primary_action
    assert "Advance one public fixture" not in primary_action

    # Peer ownership remains unchanged.
    rc, listed = run_cli("todo", "list", "--goal-id", GOAL_ID, "--todo-id", peer_p0["todo_id"])
    item = listed.get("todo") or (listed.get("items") or listed.get("todos") or [None])[0]
    assert rc == 0 and isinstance(item, dict) and item["claimed_by"] == "codex-fixture", listed

    # Adding the supervisor's own runnable Todo restores normal own-Todo priority.
    rc, own_todo = run_cli(
        "todo", "add", "--goal-id", GOAL_ID, "--role", "agent", "--priority", "P1",
        "--task-class", "advancement_task", "--claimed-by", "codex-supervisor-a",
        "--text", "Own supervisor engineering task.", "--execute",
    )
    assert rc == 0, own_todo
    rc, own_wake = run_cli(
        "quota", "should-run", "--goal-id", GOAL_ID, "--agent-id", "codex-supervisor-a",
        "--context-delivery", "off",
    )
    assert rc == 0, own_wake
    own_primary = (own_wake.get("interaction_contract") or {}).get("agent_channel", {}).get("primary_action") or ""
    assert own_todo["todo_id"] in own_primary
    assert "supervised peer health alert" not in own_primary

    bound = (
        "quota", "should-run", "--codex-app", "--goal-id", GOAL_ID,
        "--agent-id", "codex-supervisor-a", "--context-delivery", "off",
        "--turn-instance-id", "bound-supervisor", "--todo-id", own_todo["todo_id"],
    )
    rc, first = run_cli(*bound)
    assert rc == 0, first
    # A second read follows the immutable receipt, bypassing fresh frontier selection.
    rc, replay = run_cli(*bound)
    assert rc == 0 and replay["heartbeat_receipt"]["status"] == "replayed", replay
    assert replay["heartbeat_receipt"]["settlement_identity"] == first["heartbeat_receipt"]["settlement_identity"]
    assert replay["selected_todo"]["todo_id"] == own_todo["todo_id"]
    assert "supervised_peer_health_alert" not in replay["work_lane_contract"]["reason_codes"]


def test_supervisor_without_monitor_todo_receives_peer_alert_primary_action_and_disabling_supervisor_restores_reassignment(
    tmp_path: Path,
) -> None:
    """A supervisor with NO own Todo (not even a future monitor) must still get peer alert primary_action, not peer P0."""
    import io
    from contextlib import redirect_stdout
    from loopx.cli import main as cli_main

    proj = tmp_path / "proj"
    proj.mkdir(parents=True)
    reg = tmp_path / "registry.json"
    rt = tmp_path / "runtime"
    rt.mkdir(parents=True)
    base = ["--format", "json", "--registry", str(reg), "--runtime-root", str(rt)]

    def run_cli(*args: str):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main([*base, *args])
        return rc, json.loads(buf.getvalue())

    assert run_cli("connect", "--goal-id", GOAL_ID, "--project", str(proj), "--objective", "Test")[0] == 0
    for aid in ("codex-supervisor-a", "codex-fixture"):
        assert run_cli("register-agent", "--goal-id", GOAL_ID, "--agent-id", aid, "--execute")[0] == 0
    reg_doc = json.loads(reg.read_text(encoding="utf-8"))
    reg_doc["goals"][0]["coordination"]["supervisor"] = {
        "agent_id": "codex-supervisor-a",
        "supervised_agents": ["codex-fixture"],
    }
    reg.write_text(json.dumps(reg_doc, indent=2), encoding="utf-8")

    # Only the peer has a claimed P0 Todo; supervisor has ZERO own Todos.
    rc, peer_p0 = run_cli(
        "todo", "add", "--goal-id", GOAL_ID, "--role", "agent", "--priority", "P0",
        "--task-class", "advancement_task", "--claimed-by", "codex-fixture",
        "--text", "Advance one public fixture.", "--execute",
    )
    assert rc == 0, peer_p0

    turns_dir = rt / "goals" / GOAL_ID / "turns"
    turns_dir.mkdir(parents=True, exist_ok=True)
    (turns_dir / "peer-fail.json").write_text(
        json.dumps({
            "turn_key": "sha256:" + "b" * 64,
            "status": "failed",
            "result_kind": "writeback_failed",
            "receipt": {"lineage": {"goal_id": GOAL_ID, "agent_id": "codex-fixture", "todo_id": peer_p0["todo_id"]}},
        }),
        encoding="utf-8",
    )

    rc, wake = run_cli(
        "quota", "should-run", "--goal-id", GOAL_ID, "--agent-id", "codex-supervisor-a",
        "--context-delivery", "off",
    )
    assert rc == 0, wake
    assert wake["decision"] == "run" and wake["effective_action"] == "normal_run"
    lane = wake["work_lane_contract"]
    assert lane["must_attempt_work"] is True
    assert "supervised_peer_health_alert" in (lane.get("reason_codes") or [])
    assert not lane.get("selected_todo_id")
    primary_action = (wake.get("interaction_contract") or {}).get("agent_channel", {}).get("primary_action") or ""
    assert "supervised peer health alert" in primary_action
    assert "codex-fixture" in primary_action
    assert "Advance one public fixture" not in primary_action

    # Peer ownership remains unchanged.
    rc, listed = run_cli("todo", "list", "--goal-id", GOAL_ID, "--todo-id", peer_p0["todo_id"])
    item = listed.get("todo") or (listed.get("items") or listed.get("todos") or [None])[0]
    assert rc == 0 and isinstance(item, dict) and item["claimed_by"] == "codex-fixture", listed

    # Disabling supervisor config restores reassignment_required with no peer alerts.
    reg_doc["goals"][0]["coordination"].pop("supervisor", None)
    reg.write_text(json.dumps(reg_doc, indent=2), encoding="utf-8")
    rc, off = run_cli(
        "quota", "should-run", "--goal-id", GOAL_ID, "--agent-id", "codex-supervisor-a",
        "--context-delivery", "off",
    )
    assert rc == 0, off
    assert off["effective_action"] == "reassignment_required"
    assert not off.get("supervised_peer_alerts")

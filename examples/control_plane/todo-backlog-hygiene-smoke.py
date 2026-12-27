#!/usr/bin/env python3
"""Public-safe black-box smoke for per-turn & replan blocked/deferred Todo backlog hygiene."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from loopx.control_plane.quota.should_run import (  # noqa: E402
    build_quota_should_run,
)
from loopx.control_plane.work_items.progress_observation import (  # noqa: E402
    build_replan_action_packet,
    build_replan_context,
)


def main() -> int:
    sample_backlog: list[dict[str, Any]] = [
        {
            "todo_id": "todo_open_anchor",
            "status": "open",
            "claimed_by": "builder-a",
            "priority": "P0",
        },
        {
            "todo_id": "todo_done_anchor",
            "status": "done",
            "claimed_by": "builder-a",
            "priority": "P1",
        },
        {
            "todo_id": "todo_zombie_unclaimed",
            "status": "blocked",
            "claimed_by": None,
            "priority": "P1",
            "reason": "",
            "updated_at": "2026-12-04T00:00:00Z",
        },
        {
            "todo_id": "todo_overdue_self_ready",
            "status": "deferred",
            "claimed_by": "builder-a",
            "priority": "P1",
            "resume_when": "resume_at:2026-12-05T12:00:00Z",
            "resume_ready": True,
            "updated_at": "2026-12-05T11:00:00Z",
        },
        {
            "todo_id": "todo_orphaned_other_ready",
            "status": "deferred",
            "claimed_by": "ops-worker",
            "priority": "P1",
            "resume_when": "resume_at:2026-11-19T00:00:00Z",
            "resume_ready": True,
            "updated_at": "2026-11-18T00:00:00Z",
        },
        {
            "todo_id": "todo_stale_done_dep",
            "status": "deferred",
            "claimed_by": "builder-a",
            "priority": "P1",
            "resume_when": "todo_done:todo_done_anchor",
            "resume_ready": False,
        },
        {
            "todo_id": "todo_cycle_1",
            "status": "deferred",
            "claimed_by": "builder-b",
            "priority": "P2",
            "resume_when": "todo_done:todo_cycle_2",
            "resume_ready": False,
        },
        {
            "todo_id": "todo_cycle_2",
            "status": "deferred",
            "claimed_by": "builder-b",
            "priority": "P2",
            "resume_when": "todo_done:todo_cycle_1",
            "resume_ready": False,
        },
        {
            "todo_id": "todo_healthy_wait",
            "status": "deferred",
            "claimed_by": "builder-a",
            "priority": "P2",
            "resume_when": "resume_at:2026-12-10T12:00:00Z",
            "resume_ready": False,
        },
    ]

    sample_obligation = {
        "schema_version": "autonomous_replan_obligation_v0",
        "required": True,
        "obligation_id": "replan-sample-backlog01",
        "agent_id": "builder-a",
        "triggers": [{"kind": "workspace_guard_stall"}],
        "stop_condition": "stop if owner action is required",
    }
    sample_replan_ctx = cast(
        dict[str, Any],
        build_replan_context(
            sample_obligation,
            goal_id="smoke-hygiene-goal",
            agent_id="builder-a",
            newest_first_runs=(),
            todo_items=sample_backlog,
            observed_at="2026-12-07T10:00:00Z",
        ),
    )
    report = sample_replan_ctx["todo_backlog_hygiene"]
    assert report["schema_version"] == "todo_backlog_hygiene_v0", report
    assert report["totals"]["requires_replan_triage"] is True, report
    assert report["totals"]["healthy_waiting_count"] == 1, report
    assert report["counts_by_finding"]["unclaimed_unexplained_blocked"] == 1
    assert report["counts_by_finding"]["current_agent_overdue_ready_deferred"] == 1
    assert report["counts_by_finding"]["orphaned_other_agent_ready_deferred"] == 1
    assert report["counts_by_finding"]["stale_unsatisfied_done_dependency"] == 1
    assert report["counts_by_finding"]["dependency_cycle_deferred"] == 2

    # In-process TS control-plane integration across replan_context + quota should-run.
    replan_todos: list[dict[str, Any]] = [
        {
            "todo_id": "todo_open_anchor",
            "role": "agent",
            "status": "open",
            "task_class": "advancement_task",
            "action_kind": "implement",
            "claimed_by": "builder-a",
            "priority": "P0",
            "text": "[P0] Active anchor task",
        },
        {
            "todo_id": "todo_done_anchor",
            "role": "agent",
            "status": "done",
            "done": True,
            "task_class": "advancement_task",
            "claimed_by": "builder-a",
            "priority": "P1",
            "text": "[P1] Completed anchor task",
        },
        {
            "todo_id": "todo_stale_done_dep",
            "role": "agent",
            "status": "deferred",
            "task_class": "advancement_task",
            "claimed_by": "builder-a",
            "priority": "P1",
            "text": "[P1] Deferred waiting on completed anchor",
            "resume_when": "todo_done:todo_done_anchor",
            "resume_ready": False,
        },
        {
            "todo_id": "todo_dangling_dep",
            "role": "agent",
            "status": "deferred",
            "task_class": "advancement_task",
            "claimed_by": "builder-a",
            "priority": "P1",
            "text": "[P1] Deferred waiting on missing todo",
            "resume_when": "todo_done:todo_missing_999",
            "resume_ready": False,
        },
    ]
    status_payload: dict[str, Any] = {
        "ok": True,
        "registry": None,
        "goal_count": 1,
        "run_count": 0,
        "attention_queue": {
            "items": [
                {
                    "id": "smoke-hygiene-goal",
                    "goal_id": "smoke-hygiene-goal",
                    "registry_member": True,
                    "status": "active",
                    "source": "registry",
                    "coordination": {"registered_agents": ["builder-a"]},
                    "quota": {
                        "state": "eligible",
                        "reason": "eligible",
                        "compute": 1.0,
                        "window_hours": 24,
                        "slot_minutes": 15,
                        "spent_slots": 0,
                        "allowed_slots": 4,
                    },
                    "user_todos": {
                        "schema_version": "todo_summary_v0",
                        "source_section": "User Todo",
                        "total_count": 0,
                        "open_count": 0,
                        "done_count": 0,
                        "items": [],
                        "first_open_items": [],
                        "first_executable_items": [],
                    },
                    "agent_todos": {
                        "schema_version": "todo_summary_v0",
                        "source_section": "Agent Todo",
                        "total_count": len(replan_todos),
                        "open_count": 3,
                        "done_count": 1,
                        "items": replan_todos,
                        "deferred_items": [row for row in replan_todos if row["status"] == "deferred"],
                        "blocker_items": [],
                        "monitor_open_items": [],
                        "first_open_items": [replan_todos[0]],
                        "first_executable_items": [replan_todos[0]],
                    },
                }
            ]
        },
        "run_history": {
            "goals": [
                {
                    "id": "smoke-hygiene-goal",
                    "goal_id": "smoke-hygiene-goal",
                    "registry_member": True,
                    "status": "active",
                    "coordination": {"registered_agents": ["builder-a"]},
                    "quota": {
                        "compute": 1.0,
                        "window_hours": 24,
                        "slot_minutes": 15,
                        "spent_slots": 0,
                        "allowed_slots": 4,
                    },
                    "latest_runs": [],
                }
            ]
        },
    }
    quota_decision = build_quota_should_run(
        status_payload,
        goal_id="smoke-hygiene-goal",
        agent_id="builder-a",
    )
    quota_hygiene = quota_decision["todo_backlog_hygiene"]
    assert quota_hygiene["counts_by_finding"]["stale_unsatisfied_done_dependency"] == 1
    assert quota_hygiene["counts_by_finding"]["dangling_dependency_deferred"] == 1
    assert quota_hygiene["replan_triage_hint"]["triage_recommended"] is True

    # Anti-spin: accepted replan ACK citing backlog-hygiene:<digest> suppresses repeat triage.
    digest = quota_hygiene["summary_digest"]
    status_payload["run_history"]["goals"][0]["latest_runs"] = [
        {
            "goal_id": "smoke-hygiene-goal",
            "agent_id": "builder-a",
            "generated_at": "2026-12-07T11:00:00Z",
            "classification": "autonomous_replan_ack",
            "autonomous_replan_ack": {
                "schema_version": "autonomous_replan_ack_v0",
                "recorded": True,
                "agent_id": "builder-a",
                "generated_at": "2026-12-07T11:00:00Z",
                "semantic_delta": {
                    "schema_version": "replan_semantic_delta_v0",
                    "accepted": True,
                    "outcomes": ["fresh_vision_path_outcome"],
                },
            },
            "agent_vision": {"path_delta": {"evidence_refs": [f"backlog-hygiene:{digest}"]}},
        }
    ]
    quota_suppressed = build_quota_should_run(
        status_payload,
        goal_id="smoke-hygiene-goal",
        agent_id="builder-a",
    )
    assert quota_suppressed["todo_backlog_hygiene"]["summary_digest"] == digest
    assert quota_suppressed["todo_backlog_hygiene"]["replan_triage_hint"]["suppressed_by_digest"] is True
    assert quota_suppressed["todo_backlog_hygiene"]["replan_triage_hint"]["triage_recommended"] is False

    obligation = {
        "schema_version": "autonomous_replan_obligation_v0",
        "required": True,
        "obligation_id": "replan-fedcba9876543210",
        "agent_id": "builder-a",
        "triggers": [{"kind": "workspace_guard_stall"}],
        "stop_condition": "stop if owner action is required",
    }
    replan_ctx = cast(
        dict[str, Any],
        build_replan_context(
            obligation,
            goal_id="smoke-hygiene-goal",
            agent_id="builder-a",
            newest_first_runs=(),
            todo_items=replan_todos,
            observed_at="2026-12-07T10:00:00Z",
        ),
    )
    replan_pkt = cast(
        dict[str, Any],
        build_replan_action_packet(
            {**obligation, "replan_context": replan_ctx},
            goal_id="smoke-hygiene-goal",
            agent_id="builder-a",
        ),
    )
    assert replan_ctx["todo_backlog_hygiene"]["counts_by_finding"]["stale_unsatisfied_done_dependency"] == 1
    assert replan_pkt["backlog_hygiene_triage"]["triage_recommended"] is True

    print(
        json.dumps(
            {
                "ok": True,
                "actionable_hygiene_count": report["totals"]["actionable_hygiene_count"],
                "high_severity_count": report["totals"]["high_severity_count"],
                "healthy_waiting_count": report["totals"]["healthy_waiting_count"],
                "summary_digest": report["summary_digest"],
                "quota_replan_triage_digest": digest,
                "anti_spin_suppressed": quota_suppressed["todo_backlog_hygiene"]["replan_triage_hint"]["suppressed_by_digest"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

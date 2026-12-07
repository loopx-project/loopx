"""End-to-end tests for in-process TS `todo_backlog_hygiene_v0` integration
into `replan_context`, `replan_action_packet`, and `quota should-run`.
"""

from __future__ import annotations

from copy import deepcopy
import subprocess
from typing import Any, cast

import pytest

from loopx.control_plane.quota.should_run import build_quota_should_run
from loopx.control_plane.work_items.progress_observation import (
    build_replan_action_packet,
    build_replan_context,
)


def _status_payload(
    *,
    agent_items: list[dict[str, Any]],
    latest_runs: list[dict[str, Any]] | None = None,
    replan_obligation: dict[str, Any] | None = None,
    goal_id: str = "demo-hygiene-goal",
    agent_id: str = "builder-a",
) -> dict[str, Any]:
    open_count = sum(1 for row in agent_items if row.get("status") != "done" and not row.get("done"))
    done_count = sum(1 for row in agent_items if row.get("status") == "done" or row.get("done"))
    agent_todos = {
        "schema_version": "todo_summary_v0",
        "source_section": "Agent Todo",
        "total_count": len(agent_items),
        "open_count": open_count,
        "done_count": done_count,
        "items": agent_items,
        "deferred_items": [row for row in agent_items if row.get("status") == "deferred"],
        "blocker_items": [row for row in agent_items if row.get("status") == "blocked"],
        "monitor_open_items": [],
        "first_open_items": [row for row in agent_items if row.get("status") == "open"][:3],
        "first_executable_items": [row for row in agent_items if row.get("status") == "open"][:3],
    }
    item: dict[str, Any] = {
        "goal_id": goal_id,
        "status": "active",
        "source": "registry",
        "coordination": {"registered_agents": [agent_id, "peer-b"]},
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
        "agent_todos": agent_todos,
    }
    if replan_obligation is not None:
        item["autonomous_replan_obligation"] = replan_obligation
    return {
        "ok": True,
        "registry": None,
        "goal_count": 1,
        "run_count": len(latest_runs or []),
        "attention_queue": {"items": [item]},
        "run_history": {
            "goals": [
                {
                    "id": goal_id,
                    "goal_id": goal_id,
                    "registry_member": True,
                    "status": "active",
                    "coordination": {"registered_agents": [agent_id, "peer-b"]},
                    "quota": {
                        "compute": 1.0,
                        "window_hours": 24,
                        "slot_minutes": 15,
                        "spent_slots": 0,
                        "allowed_slots": 4,
                    },
                    "latest_runs": latest_runs or [],
                }
            ]
        },
    }


def _forbid_node_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail immediately if the hot path ever cold-starts a Node subprocess via backlog_hygiene_adapter."""

    def _fail_adapter(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("backlog_hygiene_adapter.triage_todo_backlog_hygiene must not run on hot paths")

    real_run = subprocess.run

    def _guarded_run(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        joined = " ".join(str(part) for part in cmd) if isinstance(cmd, (list, tuple)) else str(cmd)
        if "backlog_hygiene.ts" in joined:
            raise AssertionError(f"Hot path must not cold-start node subprocess for backlog_hygiene.ts: {joined}")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(
        "loopx.control_plane.todos.backlog_hygiene_adapter.triage_todo_backlog_hygiene",
        _fail_adapter,
    )
    monkeypatch.setattr(subprocess, "run", _guarded_run)


def test_quota_should_run_healthy_queue_stays_quiet_and_in_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_node_subprocess(monkeypatch)
    items: list[dict[str, Any]] = [
        {
            "todo_id": "todo_open_01",
            "status": "open",
            "task_class": "advancement_task",
            "action_kind": "implement",
            "claimed_by": "builder-a",
            "priority": "P1",
            "text": "[P1] Advance current feature slice",
            "updated_at": "2026-12-07T09:00:00Z",
        },
        {
            "todo_id": "todo_future_wait_02",
            "status": "deferred",
            "task_class": "advancement_task",
            "claimed_by": "builder-a",
            "priority": "P2",
            "text": "[P2] Wait for scheduled window",
            "resume_when": "resume_at:2030-01-01T00:00:00Z",
            "resume_ready": False,
            "updated_at": "2026-12-07T09:00:00Z",
        },
    ]
    before = deepcopy(items)
    payload = build_quota_should_run(
        _status_payload(agent_items=items),
        goal_id="demo-hygiene-goal",
        agent_id="builder-a",
    )

    assert payload["should_run"] is True
    assert payload["effective_action"] == "normal_run"
    hygiene = payload["todo_backlog_hygiene"]
    assert hygiene["schema_version"] == "todo_backlog_hygiene_v0"
    assert hygiene["totals"]["requires_replan_triage"] is False
    assert hygiene["totals"]["high_severity_count"] == 0
    assert hygiene["replan_triage_hint"]["triage_recommended"] is False
    assert hygiene["replan_triage_hint"]["suppressed_by_digest"] is False
    assert "backlog_hygiene_triage" not in payload["goal_frontier_projection"]
    # Pure read-only guarantee: input Todo rows are untouched.
    assert items == before


def test_quota_should_run_preserves_done_anchors_and_anti_spin_suppression(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_node_subprocess(monkeypatch)
    items: list[dict[str, Any]] = [
        {
            "todo_id": "todo_open_active",
            "status": "open",
            "task_class": "advancement_task",
            "action_kind": "implement",
            "claimed_by": "builder-a",
            "priority": "P1",
            "text": "[P1] Keep executing active work",
            "updated_at": "2026-12-07T09:00:00Z",
        },
        {
            "todo_id": "todo_done_anchor",
            "status": "done",
            "done": True,
            "task_class": "advancement_task",
            "claimed_by": "builder-a",
            "priority": "P1",
            "text": "[P1] Completed prerequisite anchor",
            "completed_at": "2026-12-06T00:00:00Z",
            "updated_at": "2026-12-06T00:00:00Z",
        },
        {
            "todo_id": "todo_stale_done_dep",
            "status": "deferred",
            "task_class": "advancement_task",
            "claimed_by": "builder-a",
            "priority": "P1",
            "text": "[P1] Dependent still deferred after done anchor",
            "resume_when": "todo_done:todo_done_anchor",
            "resume_ready": False,
            "updated_at": "2026-12-06T01:00:00Z",
        },
        {
            "todo_id": "todo_dangling_dep",
            "status": "deferred",
            "task_class": "advancement_task",
            "claimed_by": "builder-a",
            "priority": "P1",
            "text": "[P1] Dependent waiting on missing target",
            "resume_when": "todo_done:todo_missing_404",
            "resume_ready": False,
            "updated_at": "2026-12-06T01:00:00Z",
        },
    ]
    before = deepcopy(items)
    first = build_quota_should_run(
        _status_payload(agent_items=items),
        goal_id="demo-hygiene-goal",
        agent_id="builder-a",
    )

    hygiene = first["todo_backlog_hygiene"]
    assert hygiene["schema_version"] == "todo_backlog_hygiene_v0"
    assert hygiene["counts_by_finding"]["stale_unsatisfied_done_dependency"] == 1
    assert hygiene["counts_by_finding"]["dangling_dependency_deferred"] == 1
    assert hygiene["totals"]["requires_replan_triage"] is True
    assert hygiene["replan_triage_hint"]["triage_recommended"] is True
    assert hygiene["replan_triage_hint"]["suppressed_by_digest"] is False
    assert first["goal_frontier_projection"]["backlog_hygiene_triage"]["triage_recommended"] is True
    assert items == before

    # Record an accepted replan ACK referencing the exact summary_digest -> anti-spin suppresses repeats.
    digest = hygiene["summary_digest"]
    accepted_ack_run = {
        "goal_id": "demo-hygiene-goal",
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
        "agent_vision": {
            "path_delta": {
                "evidence_refs": [f"backlog-hygiene:{digest}"],
            }
        },
    }
    second = build_quota_should_run(
        _status_payload(agent_items=items, latest_runs=[accepted_ack_run]),
        goal_id="demo-hygiene-goal",
        agent_id="builder-a",
    )
    hygiene2 = second["todo_backlog_hygiene"]
    assert hygiene2["summary_digest"] == digest
    assert hygiene2["totals"]["requires_replan_triage"] is True
    assert hygiene2["replan_triage_hint"]["already_triaged"] is True
    assert hygiene2["replan_triage_hint"]["suppressed_by_digest"] is True
    assert hygiene2["replan_triage_hint"]["triage_recommended"] is False
    assert "backlog_hygiene_triage" not in second["goal_frontier_projection"]


def test_quota_should_run_low_and_medium_findings_do_not_trigger_replan_triage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_node_subprocess(monkeypatch)
    items: list[dict[str, Any]] = [
        {
            "todo_id": "todo_recent_blocked",
            "status": "blocked",
            "task_class": "blocker",
            "claimed_by": "builder-a",
            "priority": "P2",
            "reason": "waiting on review feedback",
            "text": "[P2] Temporarily blocked on review",
            "updated_at": "2030-01-01T00:00:00Z",
        },
        {
            "todo_id": "todo_waiting_on_blocked",
            "status": "deferred",
            "task_class": "advancement_task",
            "claimed_by": "builder-a",
            "priority": "P2",
            "text": "[P2] Waiting on blocked item",
            "resume_when": "todo_done:todo_recent_blocked",
            "resume_ready": False,
            "updated_at": "2030-01-01T00:00:00Z",
        },
    ]
    payload = build_quota_should_run(
        _status_payload(agent_items=items),
        goal_id="demo-hygiene-goal",
        agent_id="builder-a",
    )
    hygiene = payload["todo_backlog_hygiene"]
    assert hygiene["totals"]["actionable_hygiene_count"] == 2
    assert hygiene["totals"]["high_severity_count"] == 0
    assert hygiene["totals"]["requires_replan_triage"] is False
    assert hygiene["replan_triage_hint"]["triage_recommended"] is False
    assert "backlog_hygiene_triage" not in payload["goal_frontier_projection"]


def test_replan_context_and_action_packet_surface_and_suppress_backlog_hygiene(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_node_subprocess(monkeypatch)
    todos = [
        {
            "todo_id": "todo_done_anchor",
            "role": "agent",
            "status": "done",
            "done": True,
            "claimed_by": "builder-a",
            "priority": "P1",
        },
        {
            "todo_id": "todo_stale_done_dep",
            "role": "agent",
            "status": "deferred",
            "claimed_by": "builder-a",
            "priority": "P1",
            "resume_when": "todo_done:todo_done_anchor",
            "resume_ready": False,
        },
        {
            "todo_id": "todo_dangling_dep",
            "role": "agent",
            "status": "deferred",
            "claimed_by": "builder-a",
            "priority": "P1",
            "resume_when": "todo_done:todo_missing_999",
            "resume_ready": False,
        },
    ]
    obligation: dict[str, Any] = {
        "schema_version": "autonomous_replan_obligation_v0",
        "required": True,
        "obligation_id": "replan-0123456789abcdef",
        "agent_id": "builder-a",
        "triggers": [{"kind": "workspace_guard_stall"}],
        "stop_condition": "stop if owner action is required",
    }

    context = cast(
        dict[str, Any],
        build_replan_context(
            obligation,
            goal_id="demo-hygiene-goal",
            agent_id="builder-a",
            newest_first_runs=(),
            todo_items=todos,
            observed_at="2026-12-07T10:00:00Z",
        ),
    )
    hygiene = context["todo_backlog_hygiene"]
    assert hygiene["schema_version"] == "todo_backlog_hygiene_v0"
    assert hygiene["counts_by_finding"]["stale_unsatisfied_done_dependency"] == 1
    assert hygiene["counts_by_finding"]["dangling_dependency_deferred"] == 1
    assert hygiene["replan_triage_hint"]["triage_recommended"] is True

    packet = cast(
        dict[str, Any],
        build_replan_action_packet(
            {**obligation, "replan_context": context},
            goal_id="demo-hygiene-goal",
            agent_id="builder-a",
        ),
    )
    assert packet["backlog_hygiene_triage"]["triage_recommended"] is True
    assert packet["backlog_hygiene_triage"]["summary_digest"] == hygiene["summary_digest"]

    # When digest is already triaged, replan_action_packet suppresses the triage hint.
    suppressed_context = cast(
        dict[str, Any],
        build_replan_context(
            obligation,
            goal_id="demo-hygiene-goal",
            agent_id="builder-a",
            newest_first_runs=(),
            todo_items=todos,
            observed_at="2026-12-07T13:00:00Z",
            triaged_backlog_hygiene_digests=[hygiene["summary_digest"]],
        ),
    )
    assert suppressed_context["todo_backlog_hygiene"]["summary_digest"] == hygiene["summary_digest"]
    assert suppressed_context["todo_backlog_hygiene"]["replan_triage_hint"]["suppressed_by_digest"] is True
    assert suppressed_context["todo_backlog_hygiene"]["replan_triage_hint"]["triage_recommended"] is False
    suppressed_packet = cast(
        dict[str, Any],
        build_replan_action_packet(
            {**obligation, "replan_context": suppressed_context},
            goal_id="demo-hygiene-goal",
            agent_id="builder-a",
        ),
    )
    assert "backlog_hygiene_triage" not in suppressed_packet

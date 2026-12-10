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


def test_quota_should_run_omits_clean_hygiene_before_turn_composition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_node_subprocess(monkeypatch)
    item = {
        "todo_id": "todo_open_01",
        "status": "open",
        "task_class": "advancement_task",
        "action_kind": "implement",
        "claimed_by": "builder-a",
        "priority": "P1",
        "text": "Continue the selected work.",
    }
    payload = build_quota_should_run(
        _status_payload(agent_items=[item]),
        goal_id="demo-hygiene-goal",
        agent_id="builder-a",
    )
    assert payload["should_run"] is True
    assert payload["selected_todo"]["todo_id"] == item["todo_id"]
    assert "todo_backlog_hygiene" not in payload
    assert "backlog_hygiene_triage" not in payload["goal_frontier_projection"]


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

    foreign_ack = deepcopy(accepted_ack_run)
    foreign_ack["autonomous_replan_ack"]["agent_id"] = "builder-b"
    unaccepted_ack = deepcopy(accepted_ack_run)
    unaccepted_ack["autonomous_replan_ack"]["semantic_delta"]["accepted"] = False
    unrelated = build_quota_should_run(
        _status_payload(agent_items=items, latest_runs=[foreign_ack, unaccepted_ack]),
        goal_id="demo-hygiene-goal",
        agent_id="builder-a",
    )
    assert unrelated["todo_backlog_hygiene"]["replan_triage_hint"]["triage_recommended"] is True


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


def test_quota_and_replan_invalidate_stale_ack_when_17th_high_item_dependency_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_node_subprocess(monkeypatch)

    def _seventeen_high_items(item_17_target: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = [
            {
                "todo_id": "todo_open_active",
                "role": "agent",
                "status": "open",
                "task_class": "advancement_task",
                "action_kind": "implement",
                "claimed_by": "builder-a",
                "priority": "P1",
                "text": "[P1] Keep executing active work",
                "updated_at": "2026-12-07T09:00:00Z",
            },
        ]
        for idx in range(1, 18):
            num = f"{idx:02d}"
            target = item_17_target if idx == 17 else f"todo_missing_{num}"
            rows.append(
                {
                    "todo_id": f"todo_high_{num}",
                    "role": "agent",
                    "status": "deferred",
                    "task_class": "advancement_task",
                    "claimed_by": "builder-a",
                    "priority": "P1",
                    "text": f"[P1] Deferred dangling item {num}",
                    "resume_when": f"todo_done:{target}",
                    "resume_ready": False,
                    "updated_at": "2026-12-06T00:00:00Z",
                }
            )
        return rows

    initial_items = _seventeen_high_items("todo_missing_17_a")
    first = build_quota_should_run(
        _status_payload(agent_items=initial_items),
        goal_id="demo-hygiene-goal",
        agent_id="builder-a",
    )
    hygiene1 = first["todo_backlog_hygiene"]
    assert hygiene1["totals"]["high_severity_count"] == 17
    assert len(hygiene1["findings"]) == 16
    assert hygiene1["truncated_finding_count"] == 1
    assert all(f["todo_id"] != "todo_high_17" for f in hygiene1["findings"])
    assert first["goal_frontier_projection"]["backlog_hygiene_triage"]["triage_recommended"] is True

    digest1 = hygiene1["summary_digest"]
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
                "evidence_refs": [f"backlog-hygiene:{digest1}"],
            }
        },
    }

    # Negative case: unchanged 17-item backlog continues to be cleanly suppressed by the accepted ACK.
    unchanged = build_quota_should_run(
        _status_payload(agent_items=initial_items, latest_runs=[accepted_ack_run]),
        goal_id="demo-hygiene-goal",
        agent_id="builder-a",
    )
    hygiene_unchanged = unchanged["todo_backlog_hygiene"]
    assert hygiene_unchanged["summary_digest"] == digest1
    assert len(hygiene_unchanged["findings"]) == 16
    assert hygiene_unchanged["truncated_finding_count"] == 1
    assert hygiene_unchanged["replan_triage_hint"]["suppressed_by_digest"] is True
    assert hygiene_unchanged["replan_triage_hint"]["triage_recommended"] is False
    assert "backlog_hygiene_triage" not in unchanged["goal_frontier_projection"]

    # Positive case: mutating item #17's dependency target outside the 16-item display window
    # changes summary_digest, invalidates the old ACK, and re-emits backlog_hygiene_triage.
    mutated_items = _seventeen_high_items("todo_missing_17_b")
    after_mutation = build_quota_should_run(
        _status_payload(agent_items=mutated_items, latest_runs=[accepted_ack_run]),
        goal_id="demo-hygiene-goal",
        agent_id="builder-a",
    )
    hygiene_mutated = after_mutation["todo_backlog_hygiene"]
    assert len(hygiene_mutated["findings"]) == 16
    assert hygiene_mutated["truncated_finding_count"] == 1
    assert all(f["todo_id"] != "todo_high_17" for f in hygiene_mutated["findings"])
    assert hygiene_mutated["summary_digest"] != digest1
    assert hygiene_mutated["replan_triage_hint"]["already_triaged"] is False
    assert hygiene_mutated["replan_triage_hint"]["suppressed_by_digest"] is False
    assert hygiene_mutated["replan_triage_hint"]["triage_recommended"] is True
    assert after_mutation["goal_frontier_projection"]["backlog_hygiene_triage"]["triage_recommended"] is True
    assert (
        after_mutation["goal_frontier_projection"]["backlog_hygiene_triage"]["summary_digest"]
        == hygiene_mutated["summary_digest"]
    )

    # Same contract holds on replan_context + replan_action_packet.
    obligation: dict[str, Any] = {
        "schema_version": "autonomous_replan_obligation_v0",
        "required": True,
        "obligation_id": "replan-17items-012345",
        "agent_id": "builder-a",
        "triggers": [{"kind": "workspace_guard_stall"}],
        "stop_condition": "stop if owner action is required",
    }
    unchanged_ctx = cast(
        dict[str, Any],
        build_replan_context(
            obligation,
            goal_id="demo-hygiene-goal",
            agent_id="builder-a",
            newest_first_runs=(),
            todo_items=initial_items,
            observed_at="2026-12-07T12:00:00Z",
            triaged_backlog_hygiene_digests=[digest1],
        ),
    )
    assert unchanged_ctx["todo_backlog_hygiene"]["replan_triage_hint"]["suppressed_by_digest"] is True
    unchanged_pkt = cast(
        dict[str, Any],
        build_replan_action_packet(
            {**obligation, "replan_context": unchanged_ctx},
            goal_id="demo-hygiene-goal",
            agent_id="builder-a",
        ),
    )
    assert "backlog_hygiene_triage" not in unchanged_pkt

    mutated_ctx = cast(
        dict[str, Any],
        build_replan_context(
            obligation,
            goal_id="demo-hygiene-goal",
            agent_id="builder-a",
            newest_first_runs=(),
            todo_items=mutated_items,
            observed_at="2026-12-07T12:00:00Z",
            triaged_backlog_hygiene_digests=[digest1],
        ),
    )
    assert mutated_ctx["todo_backlog_hygiene"]["summary_digest"] == hygiene_mutated["summary_digest"]
    assert mutated_ctx["todo_backlog_hygiene"]["replan_triage_hint"]["suppressed_by_digest"] is False
    assert mutated_ctx["todo_backlog_hygiene"]["replan_triage_hint"]["triage_recommended"] is True
    mutated_pkt = cast(
        dict[str, Any],
        build_replan_action_packet(
            {**obligation, "replan_context": mutated_ctx},
            goal_id="demo-hygiene-goal",
            agent_id="builder-a",
        ),
    )
    assert mutated_pkt["backlog_hygiene_triage"]["triage_recommended"] is True
    assert mutated_pkt["backlog_hygiene_triage"]["summary_digest"] == hygiene_mutated["summary_digest"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_quota_cli_preserves_canonical_deferred_status(tmp_path, monkeypatch, provider):
    from canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime, read_fixture_todos
    from test_quota_settlement_cli import _run_cli, _write_fixture, AGENT_ID, GOAL_ID, TODO_ID
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    todos = read_fixture_todos(state)
    todos.append({
        **todos[0], "index": 1, "todo_id": "todo_review_wait",
        "text": "Wait for the prerequisite", "status": "deferred", "done": True,
        "resume_when": "todo_done:todo_review_missing",
    })
    initialize_canonical_authority(
        runtime, GOAL_ID, build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=todos, handoff_mode="soft_claim"),
        state_path=state, provider=provider,
    )
    before = state.read_bytes()

    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, cwd=project)
    assert rc == 0, guard
    assert guard["effective_action"] == "normal_run" and guard["selected_todo"]["todo_id"] == TODO_ID
    report = guard["todo_backlog_hygiene"]
    assert report["totals"]["deferred_count"] == 1
    assert report["findings"][0]["finding_code"] == "dangling_dependency_deferred"
    assert guard["goal_frontier_projection"]["backlog_hygiene_triage"]["triage_recommended"] is True

    rc, detail = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID, "--todo-id", "todo_review_wait", cwd=project)
    assert rc == 0, detail
    assert detail["todo"]["status"] == "deferred" and detail["todo"]["claimed_by"] == AGENT_ID
    assert state.read_bytes() == before

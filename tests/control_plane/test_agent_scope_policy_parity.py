"""Exact origin/main behavioral parity and oversized local-snapshot transport tests for agent_scope."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import types

import pytest

from loopx.control_plane.agents import agent_scope as head_mod
from loopx.control_plane.effect_runtime import MAX_REQUEST_BYTES


def _load_baseline_agent_scope() -> types.ModuleType | None:
    repo_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        ["git", "show", "origin/main:loopx/control_plane/agents/agent_scope.py"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return None
    mod = types.ModuleType("_baseline_agent_scope")
    mod.__package__ = "loopx.control_plane.agents"
    mod.__file__ = str(repo_root / "loopx/control_plane/agents/agent_scope.py")
    exec(compile(proc.stdout, mod.__file__, "exec"), mod.__dict__)
    return mod


def _todo(
    todo_id: str,
    text: str,
    *,
    index: int = 1,
    role: str = "agent",
    task_class: str = "advancement_task",
    status: str = "open",
    **extra: object,
) -> dict[str, object]:
    return {
        "schema_version": "todo_item_v0",
        "todo_id": todo_id,
        "index": index,
        "role": role,
        "task_class": task_class,
        "status": status,
        "done": status == "done",
        "text": text,
        **extra,
    }


def test_paired_origin_main_behavioral_parity() -> None:
    baseline = _load_baseline_agent_scope()
    if baseline is None:
        pytest.skip("git origin/main unavailable in this checkout")

    identity = {"agent_id": "peer-a", "agent_model": "peer_v1"}
    adv_lane: dict[str, object] = {
        "lane": "advancement_task",
        "must_attempt_work": True,
        "obligation": "open_agent_todo",
    }

    # 1. _scoped_user_gate_fallback parity (blocked + fallback, deferred replan, none)
    gate = _todo(
        "todo_gate",
        "Approve benchmark publish",
        role="user",
        task_class="user_gate",
        blocks_agent="peer-a",
        action_kind="benchmark_publish",
        unblocks_todo_id="todo_gated",
    )
    gated = _todo(
        "todo_gated",
        "[P0] Run benchmark publish",
        index=1,
        claimed_by="peer-a",
        action_kind="benchmark_publish",
    )
    fallback = _todo(
        "todo_docs",
        "[P1] Clean public docs",
        index=2,
        claimed_by="peer-a",
        action_kind="docs_cleanup",
    )
    user_summary: dict[str, object] = {"open_count": 1, "gate_open_items": [gate]}
    agent_summary: dict[str, object] = {
        "executable_backlog_items": [gated, fallback],
        "claim_scope": {"agent_id": "peer-a"},
    }
    assert head_mod._scoped_user_gate_fallback(user_summary, agent_summary) == (
        baseline._scoped_user_gate_fallback(user_summary, agent_summary)
    )

    # 2. _agent_scoped_user_todo_override parity (including supplementary Unicode truncation)
    long_unicode_text = ("x" * 316) + "\U00020BB7yz123"
    override_agent_summary: dict[str, object] = {
        "first_executable_items": [_todo("todo_u1", long_unicode_text, claimed_by="peer-a")]
    }
    for u_summary in (
        {"open_count": 0, "other_agent_scoped_open_count": 2},
        {"open_count": 0, "other_agent_bound_user_action_open_count": 1},
    ):
        assert head_mod._agent_scoped_user_todo_override(
            state="operator_gate",
            item={"goal_id": "g1"},
            user_todo_summary=u_summary,
            agent_todo_summary=override_agent_summary,
            agent_identity=identity,
        ) == baseline._agent_scoped_user_todo_override(
            state="operator_gate",
            item={"goal_id": "g1"},
            user_todo_summary=u_summary,
            agent_todo_summary=override_agent_summary,
            agent_identity=identity,
        )

    # 3. _agent_scope_no_candidate_frontier + _agent_lane_frontier_hint parity across all branches
    summaries: list[dict[str, object]] = [
        # exhausted
        {"current_agent_claimed_advancement_count": 0, "unclaimed_priority_open_items": []},
        # reassignment_required
        {
            "current_agent_claimed_advancement_count": 0,
            "unclaimed_priority_open_items": [],
            "claimed_advancement_open_items": [
                _todo("todo_p1", "[P0] Peer Z item", index=1, claimed_by="peer-z"),
                _todo("todo_p2", "[P1] Peer B item", index=2, claimed_by="peer-b"),
            ],
            "claim_scope": {"other_agent_claimed_open_count": 2},
        },
        # blocking handoff wait
        {
            "current_agent_claimed_advancement_count": 0,
            "unclaimed_priority_open_items": [],
            "handoff_gates": [
                _todo(
                    "todo_h1",
                    "Peer handoff",
                    index=1,
                    gate_state="blocking",
                    claimed_by="peer-b",
                    excluded_agents=["peer-a"],
                )
            ],
        },
        # cleared handoff replan
        {
            "current_agent_claimed_advancement_count": 0,
            "unclaimed_priority_open_items": [],
            "handoff_gates": [
                _todo(
                    "todo_c1",
                    "Cleared low",
                    index=2,
                    gate_state="cleared_without_successor",
                    excluded_agents=["peer-a"],
                ),
                _todo(
                    "todo_c2",
                    "Cleared high",
                    index=4,
                    gate_state="cleared_without_successor",
                    excluded_agents=["peer-a"],
                    unblocks_todo_id="todo_next_1",
                ),
            ],
        },
        # deferred resume replan
        {
            "current_agent_claimed_advancement_count": 0,
            "unclaimed_priority_open_items": [],
            "current_agent_deferred_resume_candidates": [
                _todo(
                    "todo_def1",
                    "[P0] Ready deferred",
                    index=1,
                    status="deferred",
                    claimed_by="peer-a",
                    resume_ready=True,
                )
            ],
        },
        # route continuation replan
        {
            "current_agent_claimed_advancement_count": 0,
            "unclaimed_priority_open_items": [],
            "unclaimed_route_continuation_replan_candidates": [
                _todo(
                    "todo_rt1",
                    "[P1] Route continuation",
                    index=1,
                    route_id="route-1",
                    route_continuation_replan_required=True,
                )
            ],
        },
        # monitor blocked resume replan
        {
            "current_agent_claimed_advancement_count": 0,
            "unclaimed_priority_open_items": [],
            "current_agent_monitor_blocked_resume_candidates": [
                _todo(
                    "todo_mb1",
                    "[P1] Monitor blocked",
                    index=1,
                    claimed_by="peer-a",
                    resume_ready=False,
                    blocking_monitor_todo_id="todo_mon_1",
                )
            ],
        },
        # blocked todo wait with pr_merged
        {
            "current_agent_claimed_advancement_count": 0,
            "unclaimed_priority_open_items": [],
            "items": [
                _todo(
                    "todo_pr_wait",
                    "[P1] Wait for PR merge",
                    index=1,
                    status="blocked",
                    claimed_by="peer-a",
                    resume_when="pr_merged:loopx-project/loopx#123",
                    resume_ready=False,
                    resume_condition={
                        "kind": "pr_merged",
                        "target": "loopx-project/loopx#123",
                        "satisfied": False,
                    },
                )
            ],
        },
    ]

    for summary in summaries:
        head_frontier = head_mod._agent_scope_no_candidate_frontier(
            agent_identity=identity,
            agent_todo_summary=summary,
            agent_lane_next_action=None,
            work_lane_contract=adv_lane,
            candidate_should_run=True,
        )
        base_frontier = baseline._agent_scope_no_candidate_frontier(
            agent_identity=identity,
            agent_todo_summary=summary,
            agent_lane_next_action=None,
            work_lane_contract=adv_lane,
            candidate_should_run=True,
        )
        assert head_frontier == base_frontier

        head_hint = head_mod._agent_lane_frontier_hint(
            goal_id="goal-parity",
            agent_identity=identity,
            agent_todo_summary=summary,
            agent_lane_next_action=None,
            agent_scope_frontier=head_frontier,
            work_lane_contract=adv_lane,
        )
        base_hint = baseline._agent_lane_frontier_hint(
            goal_id="goal-parity",
            agent_identity=identity,
            agent_todo_summary=summary,
            agent_lane_next_action=None,
            agent_scope_frontier=base_frontier,
            work_lane_contract=adv_lane,
        )
        assert head_hint == base_hint

    # 4. Selected-candidate priority preemption parity (due monitor & open advancement)
    deferred_p0 = _todo(
        "todo_def_p0",
        "[P0] Urgent deferred successor",
        index=1,
        status="deferred",
        claimed_by="peer-a",
        resume_ready=True,
    )
    selected_p1 = _todo("todo_open_p1", "[P1] Ordinary open work", index=2, claimed_by="peer-a")
    due_monitor_p0 = _todo(
        "todo_mon_p0",
        "[P0] Due monitor",
        index=1,
        task_class="continuous_monitor",
        claimed_by="peer-a",
    )
    preempt_summary: dict[str, object] = {
        "current_agent_deferred_resume_candidates": [deferred_p0],
    }
    assert head_mod._agent_scope_no_candidate_frontier(
        agent_identity=identity,
        agent_todo_summary=preempt_summary,
        agent_lane_next_action=selected_p1,
        work_lane_contract=None,
        candidate_should_run=True,
    ) == baseline._agent_scope_no_candidate_frontier(
        agent_identity=identity,
        agent_todo_summary=preempt_summary,
        agent_lane_next_action=selected_p1,
        work_lane_contract=None,
        candidate_should_run=True,
    )
    monitor_lane: dict[str, object] = {
        "lane": "continuous_monitor",
        "monitor_kind": "todo_monitor_due",
        "must_attempt_work": True,
        "selected_todo_id": "todo_mon_p0",
        "monitor_due_items": [due_monitor_p0],
    }
    assert head_mod._agent_scope_no_candidate_frontier(
        agent_identity=identity,
        agent_todo_summary=preempt_summary,
        agent_lane_next_action=None,
        work_lane_contract=monitor_lane,
        candidate_should_run=True,
        due_monitor_can_be_preempted=True,
        monitor_debt_active=True,
    ) == baseline._agent_scope_no_candidate_frontier(
        agent_identity=identity,
        agent_todo_summary=preempt_summary,
        agent_lane_next_action=None,
        work_lane_contract=monitor_lane,
        candidate_should_run=True,
        due_monitor_can_be_preempted=True,
        monitor_debt_active=True,
    )


def test_oversized_8mib_input_succeeds_via_local_snapshot_transport() -> None:
    padding = "oversized-agent-scope-payload-" * 35000  # ~1.05 MiB per diagnostic entry
    oversized_summary: dict[str, object] = {
        "current_agent_claimed_advancement_count": 0,
        "unclaimed_priority_open_items": [],
        "claimed_advancement_open_items": [
            _todo("todo_peer_big", "[P0] Peer item", index=1, claimed_by="peer-b"),
        ],
        "claim_scope": {"other_agent_claimed_open_count": 1},
        "diagnostic_blobs": [f"{padding}{idx}" for idx in range(9)],
    }
    raw_bytes = len(json.dumps(oversized_summary, separators=(",", ":")).encode("utf-8"))
    assert raw_bytes > MAX_REQUEST_BYTES

    frontier = head_mod._agent_scope_no_candidate_frontier(
        agent_identity={"agent_id": "peer-a", "agent_model": "peer_v1"},
        agent_todo_summary=oversized_summary,
        agent_lane_next_action=None,
        work_lane_contract={
            "lane": "advancement_task",
            "must_attempt_work": True,
            "obligation": "open_agent_todo",
        },
        candidate_should_run=True,
    )
    assert frontier is not None
    assert frontier["schema_version"] == "agent_scope_frontier_v1"
    assert frontier["action"] == "reassignment_required"
    assert frontier["other_claimants"] == ["peer-b"]

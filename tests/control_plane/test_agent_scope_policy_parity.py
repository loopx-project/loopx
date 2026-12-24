"""Exact origin/main behavioral parity and oversized local-snapshot transport tests for agent_scope."""

from __future__ import annotations

from fnmatch import fnmatch
import json
from pathlib import Path
import subprocess
import sys
import tomllib
import types

import pytest

from loopx.control_plane.agents import agent_scope as head_mod
from loopx.control_plane.agents import agent_scope_frontier as head_frontier_mod
from loopx.control_plane.effect_runtime import MAX_REQUEST_BYTES, effect_runtime_projection_result
from loopx.control_plane.goals import goal_frontier as goal_frontier_mod
from loopx.control_plane.quota.should_run_prepare import _pending_receipt_resume_is_ready
from loopx.control_plane.work_items.work_lane_context import (
    build_work_lane_context_contract,
)


def _load_baseline_agent_scope() -> types.ModuleType | None:
    repo_root = Path(__file__).resolve().parents[2]
    scope_proc = subprocess.run(
        ["git", "show", "origin/main:loopx/control_plane/agents/agent_scope.py"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    frontier_proc = subprocess.run(
        ["git", "show", "origin/main:loopx/control_plane/agents/agent_scope_frontier.py"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if (
        scope_proc.returncode != 0
        or not scope_proc.stdout
        or frontier_proc.returncode != 0
        or not frontier_proc.stdout
    ):
        return None
    frontier_mod = types.ModuleType("_baseline_agent_scope_frontier")
    frontier_mod.__package__ = "loopx.control_plane.agents"
    frontier_mod.__file__ = str(repo_root / "loopx/control_plane/agents/agent_scope_frontier.py")
    sys.modules[frontier_mod.__name__] = frontier_mod
    try:
        exec(compile(frontier_proc.stdout, frontier_mod.__file__, "exec"), frontier_mod.__dict__)
    finally:
        sys.modules.pop(frontier_mod.__name__, None)

    mod = types.ModuleType("_baseline_agent_scope")
    mod.__package__ = "loopx.control_plane.agents"
    mod.__file__ = str(repo_root / "loopx/control_plane/agents/agent_scope.py")
    pkg = sys.modules["loopx.control_plane.agents"]
    sentinel = object()
    prev_sys_mod = sys.modules.get("loopx.control_plane.agents.agent_scope_frontier", sentinel)
    prev_pkg_attr = getattr(pkg, "agent_scope_frontier", sentinel)
    sys.modules["loopx.control_plane.agents.agent_scope_frontier"] = frontier_mod
    setattr(pkg, "agent_scope_frontier", frontier_mod)
    try:
        exec(compile(scope_proc.stdout, mod.__file__, "exec"), mod.__dict__)
    finally:
        if prev_sys_mod is sentinel:
            sys.modules.pop("loopx.control_plane.agents.agent_scope_frontier", None)
        else:
            sys.modules["loopx.control_plane.agents.agent_scope_frontier"] = prev_sys_mod
        if prev_pkg_attr is sentinel:
            delattr(pkg, "agent_scope_frontier")
        else:
            setattr(pkg, "agent_scope_frontier", prev_pkg_attr)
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

    # 5. Candidate and handoff-gate selector parity against origin/main
    selector_summary: dict[str, object] = {
        "deferred_resume_candidates": [
            _todo(
                "todo_sel_def_1",
                "  [P0] Ready deferred item  ",
                index=2,
                status="deferred",
                claimed_by="peer-a",
                resume_ready=True,
            ),
            _todo(
                "todo_sel_def_1",
                "  [P0] Ready deferred item  ",
                index=2,
                status="deferred",
                claimed_by="peer-a",
                resume_ready=True,
            ),
            _todo(
                "todo_sel_def_excluded",
                "[P0] Excluded deferred",
                index=1,
                status="deferred",
                excluded_agents=["peer-a"],
                resume_ready=True,
            ),
        ],
        "current_agent_monitor_blocked_resume_candidates": [
            _todo(
                "todo_sel_mon_1",
                "[P1] Blocked by monitor",
                index=1,
                status="deferred",
                resume_ready=False,
                blocking_monitor_todo_id="todo_mon_gate",
            ),
        ],
        "handoff_gates": [
            _todo(
                "todo_sel_gate_1",
                "  Peer B gate  ",
                index=1,
                gate_state="blocking",
                excluded_agents=["peer-a"],
                claimed_by="peer-b",
            ),
            _todo(
                "todo_sel_gate_2",
                "Cleared gate",
                index=2,
                gate_state="cleared_without_successor",
                excluded_agents=["peer-a"],
            ),
        ],
        "route_continuation_replan_candidates": [
            _todo(
                "todo_sel_route_1",
                "Continue route A",
                index=1,
                route_id="route-a",
                route_continuation_reason="stale_handoff",
            ),
            _todo(
                "todo_sel_route_skip",
                "Not required",
                index=2,
                route_continuation_replan_required=False,
            ),
        ],
    }
    for agent_arg in ("peer-a", None):
        assert head_mod._agent_scope_deferred_resume_candidates(
            selector_summary, agent_id=agent_arg
        ) == baseline._agent_scope_deferred_resume_candidates(
            selector_summary, agent_id=agent_arg
        )
        assert head_mod._agent_scope_monitor_blocked_resume_candidates(
            selector_summary, agent_id=agent_arg
        ) == baseline._agent_scope_monitor_blocked_resume_candidates(
            selector_summary, agent_id=agent_arg
        )
        assert head_mod.agent_scope_blocking_handoff_gates(
            selector_summary, agent_id=agent_arg
        ) == baseline.agent_scope_blocking_handoff_gates(
            selector_summary, agent_id=agent_arg
        )
    assert head_mod._agent_scope_route_continuation_replan_candidates(
        selector_summary, agent_id="peer-a"
    ) == baseline._agent_scope_route_continuation_replan_candidates(
        selector_summary, agent_id="peer-a"
    )


def test_single_owner_ts_delegation_across_frontier_and_receipt_prepare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_actions: list[str] = []

    def _spy(method: str, params: dict[str, object]) -> object:
        if method == "agents.scope.evaluate":
            observed_actions.append(str(params.get("action") or ""))
        return effect_runtime_projection_result(method, params)

    monkeypatch.setattr(head_mod, "effect_runtime_projection_result", _spy)
    monkeypatch.setattr(head_frontier_mod, "effect_runtime_projection_result", _spy)

    identity = {"agent_id": "peer-a", "agent_model": "peer_v1"}
    adv_lane: dict[str, object] = {
        "lane": "advancement_task",
        "must_attempt_work": True,
        "obligation": "open_agent_todo",
    }

    for resume_ready in (True, False):
        deferred_summary: dict[str, object] = {
            "current_agent_claimed_advancement_count": 0,
            "unclaimed_priority_open_items": [],
            "current_agent_deferred_resume_candidates": [
                _todo(
                    "todo_shared_def",
                    "[P0] Shared deferred successor",
                    index=1,
                    status="deferred",
                    claimed_by="peer-a",
                    resume_ready=resume_ready,
                ),
            ],
        }
        observed_actions.clear()
        frontier = head_mod._agent_scope_no_candidate_frontier(
            agent_identity=identity,
            agent_todo_summary=deferred_summary,
            agent_lane_next_action=None,
            work_lane_contract=adv_lane,
            candidate_should_run=True,
        )
        receipt_ready = _pending_receipt_resume_is_ready(
            pending=True,
            goal_health_ok=True,
            state="eligible",
            summary=deferred_summary,
            identity=identity,
            todo_id="todo_shared_def",
        )
        selected_deferred = head_frontier_mod._agent_scope_deferred_resume_candidates(
            deferred_summary,
            agent_id="peer-a",
        )
        assert observed_actions == [
            "agent_scope_no_candidate_frontier",
            "deferred_resume_candidates",
            "deferred_resume_candidates",
        ]
        assert frontier is not None
        if resume_ready:
            assert frontier["action"] == "successor_replan_required"
            assert receipt_ready is True
            assert frontier["deferred_resume_candidates"] == selected_deferred
        else:
            assert frontier["action"] == "agent_scope_exhausted"
            assert receipt_ready is False
            assert selected_deferred == []

    # Monitor-blocked resume candidates share the same TS owner across frontier and work_lane_context
    monitor_summary: dict[str, object] = {
        "claim_scope": {"agent_id": "peer-a"},
        "current_agent_claimed_advancement_count": 0,
        "unclaimed_priority_open_items": [],
        "current_agent_monitor_blocked_resume_candidates": [
            _todo(
                "todo_shared_mon_blocked",
                "[P1] Blocked by monitor",
                index=1,
                status="deferred",
                claimed_by="peer-a",
                resume_ready=False,
                blocking_monitor_todo_id="todo_mon_active",
            ),
        ],
    }
    observed_actions.clear()
    monitor_frontier = head_mod._agent_scope_no_candidate_frontier(
        agent_identity=identity,
        agent_todo_summary=monitor_summary,
        agent_lane_next_action=None,
        work_lane_contract=adv_lane,
        candidate_should_run=True,
    )
    lane_contract = build_work_lane_context_contract(
        {"goal_id": "goal-shared", "state": "eligible"},
        agent_todo_summary=monitor_summary,
        advancement_allowed=True,
    )
    assert "agent_scope_no_candidate_frontier" in observed_actions
    assert "monitor_blocked_resume_candidates" in observed_actions
    assert monitor_frontier is not None
    assert monitor_frontier["action"] == "successor_replan_required"
    assert lane_contract is not None
    assert [item["todo_id"] for item in lane_contract["resume_blocked_by_monitor_items"]] == [
        item["todo_id"] for item in monitor_frontier["monitor_blocked_resume_candidates"]
    ]
    assert (
        head_frontier_mod._agent_scope_monitor_blocked_resume_candidates(
            monitor_summary,
            agent_id="peer-a",
        )
        == monitor_frontier["monitor_blocked_resume_candidates"]
    )

    # Blocking handoff gates share the same TS owner across frontier and goal_frontier
    handoff_summary: dict[str, object] = {
        "current_agent_claimed_advancement_count": 0,
        "unclaimed_priority_open_items": [],
        "handoff_gates": [
            _todo(
                "todo_shared_gate",
                "Peer B blocking handoff",
                index=1,
                gate_state="blocking",
                claimed_by="peer-b",
                excluded_agents=["peer-a"],
            ),
        ],
    }
    observed_actions.clear()
    handoff_frontier = head_mod._agent_scope_no_candidate_frontier(
        agent_identity=identity,
        agent_todo_summary=handoff_summary,
        agent_lane_next_action=None,
        work_lane_contract=adv_lane,
        candidate_should_run=True,
    )
    gate_count = goal_frontier_mod._blocking_handoff_gate_count(
        handoff_summary,
        agent_id="peer-a",
    )
    assert observed_actions == [
        "agent_scope_no_candidate_frontier",
        "blocking_handoff_gates",
    ]
    assert handoff_frontier is not None
    assert handoff_frontier["action"] == "agent_scope_wait"
    assert gate_count == len(handoff_frontier["blocking_handoff_gates"]) == 1

    # Route continuation replan candidates also delegate through agents.scope.evaluate
    route_summary: dict[str, object] = {
        "current_agent_claimed_advancement_count": 0,
        "unclaimed_priority_open_items": [],
        "unclaimed_route_continuation_replan_candidates": [
            _todo(
                "todo_shared_route",
                "[P1] Route continuation",
                index=1,
                route_id="route-shared",
                route_continuation_replan_required=True,
            ),
        ],
    }
    observed_actions.clear()
    route_frontier = head_mod._agent_scope_no_candidate_frontier(
        agent_identity=identity,
        agent_todo_summary=route_summary,
        agent_lane_next_action=None,
        work_lane_contract=adv_lane,
        candidate_should_run=True,
    )
    route_candidates = head_frontier_mod._agent_scope_route_continuation_replan_candidates(
        route_summary,
        agent_id="peer-a",
    )
    assert observed_actions == [
        "agent_scope_no_candidate_frontier",
        "route_continuation_replan_candidates",
    ]
    assert route_frontier is not None
    assert route_frontier["route_continuation_replan_candidates"] == route_candidates


def test_package_data_includes_agent_scope_policy_ts() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    ts_policy = repo_root / "loopx/control_plane/agents/agent_scope_policy.ts"
    assert ts_policy.is_file()

    root_pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    root_pkg_data = root_pyproject["tool"]["setuptools"]["package-data"]
    root_patterns = root_pkg_data.get("loopx.control_plane.agents", [])
    assert any(fnmatch(ts_policy.name, pattern) for pattern in root_patterns), root_pkg_data

    core_pyproject = tomllib.loads(
        (repo_root / "packages/loopx-core/pyproject.toml").read_text(encoding="utf-8")
    )
    core_pkg_data = core_pyproject["tool"]["setuptools"]["package-data"]
    core_patterns = [
        *core_pkg_data.get("loopx.control_plane.agents", []),
        *core_pkg_data.get("*", []),
    ]
    assert any(fnmatch(ts_policy.name, pattern) for pattern in core_patterns), core_pkg_data


def test_oversized_8mib_input_succeeds_via_local_snapshot_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane import effect_runtime

    padding = "oversized-agent-scope-payload-" * 35000  # ~1.05 MiB per diagnostic entry
    # 1. Retained field exceeding 8 MiB must actually exercise the local snapshot transport.
    retained_oversized_summary: dict[str, object] = {
        "current_agent_claimed_advancement_count": 0,
        "unclaimed_priority_open_items": [],
        "claimed_advancement_open_items": [
            _todo("todo_peer_big", "[P0] Peer item", index=1, claimed_by="peer-b"),
        ],
        "deferred_items": [
            {
                "todo_id": f"todo_done_pad_{idx}",
                "status": "done",
                "text": f"{padding}{idx}",
            }
            for idx in range(9)
        ],
        "claim_scope": {"other_agent_claimed_open_count": 1},
    }
    retained_bytes = len(
        json.dumps(retained_oversized_summary, separators=(",", ":")).encode("utf-8")
    )
    assert retained_bytes > MAX_REQUEST_BYTES

    snapshot_sizes: list[int] = []
    orig_prepare = effect_runtime._prepare_private_snapshot_file

    def tracked_prepare(path: Path, data: bytes | None = None) -> None:
        if data is not None:
            snapshot_sizes.append(len(data))
        orig_prepare(path, data)

    monkeypatch.setattr(effect_runtime, "_prepare_private_snapshot_file", tracked_prepare)

    frontier = head_mod._agent_scope_no_candidate_frontier(
        agent_identity={"agent_id": "peer-a", "agent_model": "peer_v1"},
        agent_todo_summary=retained_oversized_summary,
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
    assert len(snapshot_sizes) == 1
    assert snapshot_sizes[0] > MAX_REQUEST_BYTES

    # 2. Control: oversized unreferenced fields are trimmed before transport (0 snapshots).
    snapshot_sizes.clear()
    trimmed_summary: dict[str, object] = {
        "current_agent_claimed_advancement_count": 0,
        "unclaimed_priority_open_items": [],
        "claimed_advancement_open_items": [
            _todo("todo_peer_big", "[P0] Peer item", index=1, claimed_by="peer-b"),
        ],
        "claim_scope": {"other_agent_claimed_open_count": 1},
        "diagnostic_blobs": [f"{padding}{idx}" for idx in range(9)],
    }
    assert len(json.dumps(trimmed_summary, separators=(",", ":")).encode("utf-8")) > MAX_REQUEST_BYTES
    trimmed_frontier = head_mod._agent_scope_no_candidate_frontier(
        agent_identity={"agent_id": "peer-a", "agent_model": "peer_v1"},
        agent_todo_summary=trimmed_summary,
        agent_lane_next_action=None,
        work_lane_contract={
            "lane": "advancement_task",
            "must_attempt_work": True,
            "obligation": "open_agent_todo",
        },
        candidate_should_run=True,
    )
    assert trimmed_frontier == frontier
    assert snapshot_sizes == []

    # 3. Disabling snapshot transport must fail on truly oversized retained input.
    def failing_prepare(path: Path, data: bytes | None = None) -> None:
        raise OSError("snapshot transport disabled")

    monkeypatch.setattr(effect_runtime, "_prepare_private_snapshot_file", failing_prepare)
    with pytest.raises(effect_runtime.EffectRuntimeStartupError) as exc_info:
        head_mod._agent_scope_no_candidate_frontier(
            agent_identity={"agent_id": "peer-a", "agent_model": "peer_v1"},
            agent_todo_summary=retained_oversized_summary,
            agent_lane_next_action=None,
            work_lane_contract={
                "lane": "advancement_task",
                "must_attempt_work": True,
                "obligation": "open_agent_todo",
            },
            candidate_should_run=True,
        )
    assert isinstance(exc_info.value.__cause__, OSError)
    assert "snapshot transport disabled" in str(exc_info.value.__cause__)

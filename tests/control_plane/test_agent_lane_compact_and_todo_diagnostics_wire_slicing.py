from __future__ import annotations

from copy import deepcopy
import json
from typing import Any

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.status import agent_lane_projection as projection_mod
from loopx.control_plane.todos import contract as contract_mod


def _sample_status_payload(agent_id: str) -> dict[str, Any]:
    peer_agent = "peer-agent-b"
    frontier = {
        "schema_version": "goal_frontier_v0",
        "goal_id": "goal-alpha",
        "agent_id": agent_id,
        "source": "projection",
        "replan_required": False,
        "remaining_advancement_frontier": [],
        "deferred_successors": [],
        "monitor_only_lanes": [],
        "normalized_progress": {"completed": 2},
        "vision_wait_state": None,
        "autonomy_blockers": [],
        "acceptance_gaps": [
            {
                "kind": "acceptance_check",
                "state": "open",
                "source": "contract",
                "agent_id": agent_id,
                "replan_trigger_source": "audit",
                "reason_code": "gap_1",
                "component_checks": [],
                "resolution_hint": "verify check",
                "unused_huge_detail": "detail " * 400,
            },
            {"kind": "second_gap", "unused_huge_detail": "more " * 400},
        ],
        "vision_continuation_audit": {
            "schema_version": "vision_audit_v0",
            "agent_id": agent_id,
            "required": False,
            "decision": "continue",
            "trigger_count": 0,
            "trigger_kinds": [],
            "acceptance_requirements": ["req-1", "req-2"],
            "authoritative_evidence_kinds": ["test"],
            "required_before_closeout": ["artifact"],
            "vision_gap_judge": {
                "schema_version": "judge_v0",
                "goal_id": "goal-alpha",
                "agent_id": agent_id,
                "done": False,
                "decision": "continue",
                "reason": "work remains",
                "unused_trace": "trace " * 300,
            },
        },
    }
    shared_action = {"todo_id": "todo_1", "title": "Ship slice"}
    return {
        "attention_queue": {
            "available": True,
            "item_count": 2,
            "autonomous_backlog_candidates": [{"blob": "candidate " * 300}],
            "autonomous_monitor_candidates": [{"blob": "monitor " * 300}],
            "items": [
                {
                    "goal_id": "goal-alpha",
                    "recommended_action": "keep local untouched",
                    "agent_todos": {"items": [{"todo_id": "t1", "text": "untouched " * 200}]},
                    "user_todos": {"items": [{"todo_id": "u1", "text": "untouched " * 150}]},
                    "goal_frontier_projection": deepcopy(frontier),
                    "active_state_next_action": deepcopy(shared_action),
                    "agent_lane_next_action": {"todo_id": "todo_1", "agent_id": agent_id},
                    "project_asset": {
                        "next_action": deepcopy(shared_action),
                        "active_state_next_action": deepcopy(shared_action),
                        "agent_lane_next_action": {"todo_id": "todo_1", "agent_id": agent_id},
                        "goal_frontier_projection": deepcopy(frontier),
                        "execution_profile": {"mode": "fast", "notes": "keep " * 120},
                        "latest_validation": {"ok": True},
                    },
                    "goal_channel_projection": {
                        "schema_version": "goal_channel_v0",
                        "next_action": {"todo_id": "todo_1"},
                        "agent_todos": [{"todo_id": f"a{idx}", "body": "x" * 200} for idx in range(6)],
                        "user_todos": [{"todo_id": f"u{idx}", "body": "y" * 200} for idx in range(3)],
                        "recent_events": [{"event": idx, "detail": "z" * 200} for idx in range(5)],
                        "active_leases": {f"lease-{idx}": {"holder": agent_id, "meta": "m" * 200} for idx in range(4)},
                        "source_warnings": "warning-text",
                    },
                },
                {
                    "goal_id": "goal-beta",
                    "goal_frontier_projection": deepcopy(frontier),
                    "project_asset": {"non_canonical_only": "keep-me"},
                },
            ],
        },
        "run_history": {
            "available": True,
            "run_count": 12,
            "goal_count": 2,
            "recent_runs": [
                {
                    "goal_id": "goal-alpha",
                    "agent_id": peer_agent,
                    "classification": "delivery",
                    "generated_at": "2026-12-21T01:00:00Z",
                    "recommended_action": "peer action",
                    "narrative_blob": "peer " * 500,
                },
                {
                    "goal_id": "goal-alpha",
                    "agent_id": agent_id,
                    "classification": "delivery",
                    "generated_at": "2026-12-21T02:00:00Z",
                    "lifecycle_phase": "executing",
                    "lifecycle_flags": ["active"],
                    "recommended_action": "current action " + ("a" * 300),
                    "narrative_blob": "self-first " * 500,
                },
                {
                    "goal_id": "goal-alpha",
                    "agent_id": agent_id,
                    "classification": "delivery",
                    "generated_at": "2026-12-21T01:30:00Z",
                    "recommended_action": "older self action",
                    "narrative_blob": "self-older " * 500,
                },
            ],
            "goals": [
                {
                    "id": "goal-alpha",
                    "acceptance_observation": {"huge": "obs " * 3000},
                    "latest_runs": [{"blob": "run " * 500}],
                    "semantic_history": {
                        "schema_version": "semantic_history_v0",
                        "agents": [
                            {"agent_id": peer_agent, "summary": "peer " * 800},
                            {"agent_id": agent_id, "summary": "self-summary"},
                        ],
                        "latest_owner_correction_run": {"run_id": "corr-1", "note": "keep"},
                    },
                },
                {
                    "id": "goal-unmatched",
                    "acceptance_observation": {"huge": "skip " * 2000},
                    "semantic_history": {
                        "schema_version": "semantic_history_v0",
                        "agents": [{"agent_id": peer_agent, "summary": "other " * 600}],
                    },
                },
            ],
        },
        "agent_management_projection": {
            "schema_version": "agent_mgmt_v0",
            "generated_at": "2026-12-21T02:00:00Z",
            "goal_id": "goal-alpha",
            "mode": "multi_agent",
            "source_summary": {"total": 2},
            "truth_contract": {"version": 1},
            "unused_diagnostic_dump": "diag " * 800,
            "agents": [
                {"agent_id": peer_agent, "huge_profile": "peer " * 800},
                {"agent_id": agent_id, "role": "supervisor"},
                {"agent_id": agent_id, "huge_duplicate": "dup " * 500},
            ],
        },
    }


def test_compact_agent_lane_wire_slicing_matches_unsliced_exact_parity(monkeypatch: Any) -> None:
    agent_id = "agent-alpha"
    unsliced_payload = _sample_status_payload(agent_id)
    sliced_payload = deepcopy(unsliced_payload)

    unsliced_request = {
        "agent_id": agent_id,
        "attention_queue": unsliced_payload["attention_queue"],
        "run_history": unsliced_payload["run_history"],
        "agent_management_projection": unsliced_payload["agent_management_projection"],
    }
    unsliced_result = effect_runtime.effect_runtime_result(
        "status.agent_lane_projection.compact", unsliced_request
    )
    updates = unsliced_result["updates"]
    for idx, new_item in enumerate(updates["attention_queue_items"]):
        unsliced_payload["attention_queue"]["items"][idx].clear()
        unsliced_payload["attention_queue"]["items"][idx].update(new_item)
    for key in ("run_history", "agent_management_projection", "agent_lane_status_payload_compaction"):
        if key in updates:
            unsliced_payload[key] = updates[key]

    captured_requests: list[dict[str, Any]] = []
    captured_responses: list[dict[str, Any]] = []
    real_call = projection_mod.effect_runtime_result

    def spy(action: str, params: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        captured_requests.append(deepcopy(params))
        response = real_call(action, params, *args, **kwargs)
        captured_responses.append(deepcopy(response))
        return response

    monkeypatch.setattr(projection_mod, "effect_runtime_result", spy)
    projection_mod.compact_agent_lane_status_payload_for_display(sliced_payload, agent_id=agent_id)

    assert sliced_payload == unsliced_payload
    assert len(captured_requests) == 1
    unsliced_req_bytes = len(json.dumps(unsliced_request).encode("utf-8"))
    sliced_req_bytes = len(json.dumps(captured_requests[0]).encode("utf-8"))
    unsliced_res_bytes = len(json.dumps(unsliced_result).encode("utf-8"))
    sliced_res_bytes = len(json.dumps(captured_responses[0]).encode("utf-8"))
    assert sliced_req_bytes * 3 < unsliced_req_bytes
    assert sliced_res_bytes < unsliced_res_bytes


def test_todo_contract_diagnostics_omits_none_fields_with_exact_parity(monkeypatch: Any) -> None:
    todos: list[dict[str, Any]] = [
        {
            "todo_id": f"todo_{idx}",
            "role": "agent",
            "status": "done",
            "task_class": "delivery",
            "blocks_agent": None,
            "global_gate": None,
            "bound_agent": None,
            "goal_bound": None,
            "claimed_by": "agent-alpha",
            "excluded_agents": None,
            "removed_continuation_policy": None,
            "archive_state": None,
        }
        for idx in range(40)
    ]
    todos.extend(
        [
            {
                "todo_id": "todo_bad_status",
                "role": "agent",
                "status": "unknown_status",
                "task_class": None,
                "blocks_agent": "agent-alpha",
                "excluded_agents": ["agent-alpha", "ghost-agent"],
                "claimed_by": "agent-alpha",
                "removed_continuation_policy": "primary_review",
                "archive_state": None,
            },
            {
                "todo_id": "todo_user_gate_unscoped",
                "role": "user",
                "status": "open",
                "task_class": "user_gate",
                "blocks_agent": None,
                "global_gate": False,
                "bound_agent": None,
                "goal_bound": False,
                "claimed_by": None,
                "excluded_agents": None,
                "removed_continuation_policy": None,
                "archive_state": None,
            },
        ]
    )
    registered_agents = ["agent-alpha", "agent-beta"]
    terminal_statuses = frozenset({"done", "cancelled"})

    unsliced_rows = [
        {field: todo.get(field) for field in contract_mod.TODO_CONTRACT_DIAGNOSTIC_FIELDS}
        for todo in todos
    ]
    unsliced_result = effect_runtime.effect_runtime_result(
        "todo.contract_diagnostics.evaluate",
        {
            "schema_version": "todo_contract_diagnostics_request_v0",
            "todos": unsliced_rows,
            "registered_agents": registered_agents,
            "terminal_statuses": sorted(terminal_statuses),
        },
    )

    captured_payloads: list[dict[str, Any]] = []
    real_call = contract_mod.effect_runtime_result

    def spy(action: str, params: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        captured_payloads.append(deepcopy(params))
        return real_call(action, params, *args, **kwargs)

    monkeypatch.setattr(contract_mod, "effect_runtime_result", spy)
    sliced_result = contract_mod.todo_contract_diagnostics(
        todos=todos,
        registered_agents=registered_agents,
        terminal_statuses=terminal_statuses,
    )

    assert sliced_result == {
        "checked": unsliced_result["checked"],
        "diagnostics": unsliced_result["diagnostics"],
    }
    assert len(captured_payloads) == 1
    assert all(
        all(value is not None for value in row.values())
        for row in captured_payloads[0]["todos"]
    )
    unsliced_bytes = len(json.dumps(unsliced_rows).encode("utf-8"))
    sliced_bytes = len(json.dumps(captured_payloads[0]["todos"]).encode("utf-8"))
    assert sliced_bytes * 1.5 < unsliced_bytes


def test_compact_status_bounds_todos_only_project_asset_empty_intersection_roundtrip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = "LOCAL_ONLY_TODO_BODY_MARKER"

    def build_payload(body_len: int, *, include_top_frontier: bool) -> dict[str, Any]:
        item: dict[str, Any] = {
            "goal_id": "goal-todos-only",
            "status": "active",
            "project_asset": {
                "agent_todos": {
                    "open_count": 1,
                    "items": [{"todo_id": "todo_1", "text": f"{marker}:{'x' * body_len}"}],
                }
            },
        }
        if include_top_frontier:
            item["goal_frontier_projection"] = {
                "schema_version": "goal_frontier_projection_v1",
                "effective_action": "normal_run",
                "debug_extra": "kept-or-compacted",
            }
        return {"ok": True, "attention_queue": {"items": [item]}}

    real_call = projection_mod.effect_runtime_result
    for include_top_frontier in (False, True):
        wire_sizes: list[tuple[int, int]] = []
        for body_len in (256, 32768):
            raw = build_payload(body_len, include_top_frontier=include_top_frontier)
            expected = real_call(
                "status.agent_lane_projection.compact",
                {
                    "agent_id": "peer-a",
                    "attention_queue": deepcopy(raw["attention_queue"]),
                    "run_history": None,
                    "agent_management_projection": None,
                },
            )
            expected_payload = deepcopy(raw)
            if isinstance(expected, dict) and expected.get("applied") and isinstance(expected.get("updates"), dict):
                updates = expected["updates"]
                if "attention_queue_items" in updates:
                    expected_payload["attention_queue"]["items"] = updates["attention_queue_items"]
                for key in ("run_history", "agent_management_projection", "agent_lane_status_payload_compaction"):
                    if key in updates:
                        expected_payload[key] = updates[key]

            captured_io: list[tuple[str, str]] = []

            def spy(action: str, params: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
                res = real_call(action, params, *args, **kwargs)
                captured_io.append((json.dumps(params), json.dumps(res)))
                return res

            monkeypatch.setattr(projection_mod, "effect_runtime_result", spy)
            compacted = deepcopy(raw)
            projection_mod.compact_agent_lane_status_payload_for_display(compacted, agent_id="peer-a")
            monkeypatch.setattr(projection_mod, "effect_runtime_result", real_call)

            assert compacted == expected_payload
            assert "__loopx_nonempty_asset__" not in compacted["attention_queue"]["items"][0]["project_asset"]
            assert len(captured_io) == 1
            req_json, res_json = captured_io[0]
            assert marker not in req_json
            assert marker not in res_json
            wire_sizes.append((len(req_json), len(res_json)))

        # Scaling local todo body 128x must not grow wire request or response bytes.
        assert wire_sizes[0] == wire_sizes[1]

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from control_plane.canonical_authority_fixture import (
    initialize_canonical_source_fixture,
    isolate_sqlite_runtime,
)

import loopx.summary_all as summary_all
from loopx.control_plane.effect_runtime import MAX_REQUEST_BYTES
from loopx.control_plane.goals.contract_health import (
    contract_error_diagnostic,
    contract_error_views,
)
from loopx.paths import global_registry_path


def patch_manager_reads(
    monkeypatch,
    *,
    status_payload: dict[str, object],
    quota_payloads: dict[str, dict[str, object]],
) -> None:
    monkeypatch.setattr(summary_all, "collect_status", lambda **_: status_payload)
    monkeypatch.setattr(
        summary_all,
        "build_quota_should_run",
        lambda _status, *, goal_id, agent_id: quota_payloads[goal_id],
    )


def build_global_gates(tmp_path, *, agent_id=None, limit=8):
    return summary_all.build_global_gates(
        registry_path=tmp_path / "registry.json",
        runtime_root_override=None,
        agent_id=agent_id,
        limit=limit,
    )


def controller_quota(goal_id: str, *, agent_id: str | None = None) -> dict[str, object]:
    payload: dict[str, object] = {
        "ok": True,
        "goal_id": goal_id,
        "state": "operator_gate",
        "recommended_action": "Wait for the controller decision.",
        "user_todo_summary": {"open_count": 0, "gate_open_items": []},
        "interaction_contract": {"user_channel": {"action_required": False}},
    }
    if agent_id:
        payload["agent_identity"] = {"agent_id": agent_id, "registered": True}
    return payload


def _collect_daily_summary(tmp_path):
    return summary_all.build_summary_all(
        registry_path=tmp_path / "registry.json",
        runtime_root_override=None,
        agent_id=None,
        time_range="24h",
        limit=5,
    )


def test_blocked_visible_todo_is_not_counted_as_runnable(monkeypatch, tmp_path) -> None:
    status_payload = {
        "attention_queue": {
            "items": [{"goal_id": "blocked-goal", "waiting_on": "user"}],
        },
        "global_registry": {"findings": []},
    }
    quota_payload = {
        "goal_id": "blocked-goal",
        "state": "operator_gate",
        "recommended_action": "Wait for approval.",
        "agent_lane_next_action": {
            "todo_id": "todo-blocked",
            "text": "Run after approval.",
            "status": "open",
        },
        "user_todo_summary": {
            "open_count": 1,
            "items": [{"todo_id": "gate-1", "text": "Approve this run?"}],
        },
        "interaction_contract": {
            "user_channel": {
                "action_required": True,
                "question": "Approve this run?",
            },
        },
    }

    monkeypatch.setattr(summary_all, "collect_status", lambda **_: status_payload)
    monkeypatch.setattr(
        summary_all,
        "build_quota_should_run",
        lambda *_args, **_kwargs: quota_payload,
    )

    payload = _collect_daily_summary(tmp_path)

    assert payload["groups"]["runnable_agent_work"] == []
    assert len(payload["todos"]) == 1
    assert payload["summary"]["runnable_todo_count"] == 0
    assert payload["gates"] == [
        {
            "gate_id": "blocked-goal:user-gate",
            "goal_id": "blocked-goal",
            "owner": "user",
            "blocks": ["gate-1"],
            "question": "Approve this run?",
            "next_safe_action": (
                "Wait for the projected user/controller decision before "
                "running the blocked path."
            ),
        }
    ]


def test_summary_all_reuses_status_recent_run_projection(
    monkeypatch,
    tmp_path,
) -> None:
    recent_run = {
        "goal_id": "progress-goal",
        "generated_at": "2099-01-01T00:00:00Z",
        "classification": "state_refreshed",
        "recommended_action": "Continue the bounded work.",
    }
    status_payload = {
        "ok": True,
        "attention_queue": {"items": []},
        "global_registry": {"findings": []},
        "run_history": {"recent_runs": [recent_run]},
    }
    calls: list[dict[str, object]] = []

    def collect_status(**kwargs: object) -> dict[str, object]:
        calls.append(kwargs)
        return status_payload

    monkeypatch.setattr(summary_all, "collect_status", collect_status)

    payload = summary_all.build_summary_all(
        registry_path=tmp_path / "registry.json",
        runtime_root_override=None,
        agent_id=None,
        time_range="99999d",
        limit=3,
    )

    assert calls[0]["recent_run_limit"] == 6
    assert payload["recent_progress"] == [
        {
            "goal_id": "progress-goal",
            "generated_at": "2099-01-01T00:00:00Z",
            "classification": "state_refreshed",
            "recommended_action": "Continue the bounded work.",
        }
    ]


def test_global_gates_uses_formal_exact_todo_link(monkeypatch, tmp_path) -> None:
    status_payload = {
        "ok": True,
        "attention_queue": {"items": [{"goal_id": "linked-goal", "waiting_on": "user"}]}
    }
    quota_payload = {
        "ok": True,
        "goal_id": "linked-goal",
        "state": "operator_gate",
        "recommended_action": "Wait for approval.",
        "agent_todo_summary": {
            "first_open_items": [{"todo_id": "todo-blocked", "status": "blocked"}],
        },
        "user_todo_summary": {
            "open_count": 1,
            "gate_open_items": [
                {
                    "todo_id": "gate-1",
                    "task_class": "user_gate",
                    "text": "Approve this run?",
                    "unblocks_todo_id": "todo-blocked",
                }
            ],
        },
        "interaction_contract": {
            "user_channel": {
                "action_required": True,
                "question": "Approve this run?",
            },
        },
    }
    patch_manager_reads(
        monkeypatch,
        status_payload=status_payload,
        quota_payloads={"linked-goal": quota_payload},
    )

    payload = build_global_gates(tmp_path)

    assert payload["gates"] == [
        {
            "gate_id": "gate-1",
            "goal_id": "linked-goal",
            "owner": "user",
            "waiting_on": "user",
            "blocks": ["todo-blocked"],
            "question": "Approve this run?",
            "next_safe_action": (
                "Wait for the projected user/controller decision before "
                "running the blocked path."
            ),
        }
    ]


def test_global_gates_action_required_owns_shared_route(monkeypatch, tmp_path) -> None:
    status_payload = {
        "ok": True,
        "attention_queue": {
            "items": [
                {
                    "goal_id": "action-required-goal",
                    "waiting_on": "user_or_controller",
                    "operator_question": "Lower-precedence operator question?",
                }
            ]
        }
    }
    quota_payload = {
        "ok": True,
        "goal_id": "action-required-goal",
        "gate_id": "explicit-quota-gate",
        "recommended_action": "Lower-precedence recommendation.",
        "user_todo_summary": {"open_count": 0, "gate_open_items": []},
        "interaction_contract": {
            "user_channel": {
                "action_required": True,
                "question": "Scoped user question?",
            }
        },
    }
    patch_manager_reads(
        monkeypatch,
        status_payload=status_payload,
        quota_payloads={"action-required-goal": quota_payload},
    )

    payload = build_global_gates(tmp_path)

    gate = payload["gates"][0]
    assert gate["gate_id"] == "explicit-quota-gate"
    assert gate["owner"] == "user"
    assert gate["waiting_on"] == "user_or_controller"
    assert gate["question"] == "Scoped user question?"
    assert gate["blocks"] == ["action-required-goal"]


def test_global_gates_does_not_treat_plain_user_todo_as_gate(monkeypatch, tmp_path) -> None:
    status_payload = {
        "ok": True,
        "attention_queue": {"items": [{"goal_id": "plain-user-todo", "waiting_on": "agent"}]}
    }
    quota_payload = {
        "ok": True,
        "goal_id": "plain-user-todo",
        "state": "operator_gate",
        "user_todo_summary": {
            "open_count": 1,
            "first_open_items": [
                {
                    "todo_id": "user-action-1",
                    "task_class": "user_action",
                    "text": "Review this later.",
                }
            ],
        },
        "interaction_contract": {"user_channel": {"action_required": False}},
    }
    patch_manager_reads(
        monkeypatch,
        status_payload=status_payload,
        quota_payloads={"plain-user-todo": quota_payload},
    )

    payload = build_global_gates(tmp_path)

    assert payload["gates"] == []
    assert payload["summary"]["open_gate_count"] == 0


def test_global_gates_uses_decision_scope_then_goal_fallback(monkeypatch, tmp_path) -> None:
    scope = {"kind": "production", "granularity": "project", "scope_key": "deploy"}
    status_payload = {
        "ok": True,
        "attention_queue": {
            "items": [
                {"goal_id": "scoped-goal", "waiting_on": "user"},
                {
                    "goal_id": "controller-goal",
                    "waiting_on": "controller",
                    "operator_question": "Should the controller attach this adapter?",
                },
            ]
        }
    }
    scoped_quota = {
        "ok": True,
        "goal_id": "scoped-goal",
        "state": "operator_gate",
        "agent_todo_summary": {
            "first_open_items": [
                {
                    "todo_id": "deploy-todo",
                    "status": "blocked",
                    "required_decision_scopes": [scope],
                }
            ]
        },
        "user_todo_summary": {
            "open_count": 1,
            "gate_open_items": [
                {
                    "todo_id": "deploy-gate",
                    "task_class": "user_gate",
                    "text": "Approve production deployment?",
                    "decision_scope": scope,
                }
            ],
        },
        "interaction_contract": {"user_channel": {"action_required": True}},
    }
    controller_payload = controller_quota("controller-goal")
    controller_payload["agent_lane_next_action"] = {
        "todo_id": "selected-runnable-todo",
        "status": "open",
    }
    patch_manager_reads(
        monkeypatch,
        status_payload=status_payload,
        quota_payloads={
            "scoped-goal": scoped_quota,
            "controller-goal": controller_payload,
        },
    )

    payload = build_global_gates(tmp_path)

    assert payload["gates"][0]["blocks"] == ["deploy-todo"]
    assert payload["groups"]["blocked_work"][0]["top_todo_id"] == "deploy-todo"
    controller_gate = payload["gates"][1]
    assert controller_gate["owner"] == "controller"
    assert controller_gate["waiting_on"] == "controller"
    assert controller_gate["question"] == "Should the controller attach this adapter?"
    assert controller_gate["blocks"] == ["controller-goal"]
    assert "top_todo_id" not in payload["groups"]["blocked_work"][1]


def test_global_gates_preserves_shared_route_with_supported_owner(monkeypatch, tmp_path) -> None:
    status_payload = {
        "ok": True,
        "attention_queue": {
            "items": [
                {
                    "goal_id": "shared-goal",
                    "waiting_on": "user_or_controller",
                    "operator_question": "Who should resolve this gate?",
                }
            ]
        }
    }
    patch_manager_reads(
        monkeypatch,
        status_payload=status_payload,
        quota_payloads={"shared-goal": controller_quota("shared-goal")},
    )

    payload = build_global_gates(tmp_path)

    gate = payload["gates"][0]
    assert gate["owner"] == "controller"
    assert gate["waiting_on"] == "user_or_controller"
    assert gate["owner"] != "user_or_controller"


def test_global_gates_agent_scope_drops_goal_controller_route_when_quota_is_runnable(
    monkeypatch, tmp_path
) -> None:
    agent_id = "codex-runnable"
    status_payload = {
        "ok": True,
        "attention_queue": {
            "items": [
                {
                    "goal_id": "runnable-goal",
                    "waiting_on": "controller",
                    "operator_question": "Resolve another lane's gate?",
                }
            ]
        },
    }
    quota_payload = {
        "ok": True,
        "goal_id": "runnable-goal",
        "state": "eligible",
        "agent_identity": {"agent_id": agent_id, "registered": True},
        "selected_todo": {"todo_id": "runnable-todo", "status": "open"},
        "agent_lane_next_action": {
            "todo_id": "runnable-todo",
            "status": "open",
        },
        "user_todo_summary": {"open_count": 0, "gate_open_items": []},
        "interaction_contract": {"user_channel": {"action_required": False}},
    }
    patch_manager_reads(
        monkeypatch,
        status_payload=status_payload,
        quota_payloads={"runnable-goal": quota_payload},
    )

    payload = build_global_gates(tmp_path, agent_id=agent_id)

    assert payload["gates"] == []
    assert payload["lanes"] == []
    assert payload["groups"]["blocked_work"] == []
    assert payload["summary"]["open_gate_count"] == 0
    assert payload["summary"]["blocked_lane_count"] == 0


def test_global_gates_agent_scope_preserves_scoped_controller_gate(
    monkeypatch, tmp_path
) -> None:
    agent_id = "codex-controller-gated"
    status_payload = {
        "ok": True,
        "attention_queue": {
            "items": [
                {
                    "goal_id": "controller-gated-goal",
                    "waiting_on": "controller",
                    "operator_question": "Resolve this scoped controller gate?",
                }
            ]
        },
    }
    patch_manager_reads(
        monkeypatch,
        status_payload=status_payload,
        quota_payloads={
            "controller-gated-goal": controller_quota(
                "controller-gated-goal", agent_id=agent_id
            )
        },
    )

    payload = build_global_gates(tmp_path, agent_id=agent_id)

    assert [gate["goal_id"] for gate in payload["gates"]] == [
        "controller-gated-goal"
    ]
    assert payload["gates"][0]["owner"] == "controller"
    assert payload["lanes"][0]["status"] == "operator_gate"
    assert payload["groups"]["blocked_work"] == payload["lanes"]


def test_global_gates_filters_every_group_to_requested_agent(monkeypatch, tmp_path) -> None:
    status_payload = {
        "ok": True,
        "attention_queue": {
            "items": [
                {
                    "goal_id": "included-goal",
                    "waiting_on": "controller",
                    "operator_question": "Resolve included gate?",
                },
                {
                    "goal_id": "excluded-goal",
                    "waiting_on": "controller",
                    "operator_question": "Resolve excluded gate?",
                },
            ]
        }
    }
    patch_manager_reads(
        monkeypatch,
        status_payload=status_payload,
        quota_payloads={
            "included-goal": controller_quota(
                "included-goal", agent_id="codex-main-control"
            ),
            "excluded-goal": controller_quota("excluded-goal", agent_id="other-agent"),
        },
    )

    payload = build_global_gates(tmp_path, agent_id="codex-main-control")

    assert [gate["goal_id"] for gate in payload["gates"]] == ["included-goal"]
    assert [lane["goal_id"] for lane in payload["lanes"]] == ["included-goal"]
    assert [lane["goal_id"] for lane in payload["groups"]["blocked_work"]] == [
        "included-goal"
    ]
    assert payload["summary"]["open_gate_count"] == 1
    assert payload["summary"]["blocked_lane_count"] == 1


def test_global_gates_scans_until_gate_limit_after_normalization(monkeypatch, tmp_path) -> None:
    non_gate_items = [
        {"goal_id": f"ordinary-{index}", "waiting_on": "agent"} for index in range(40)
    ]
    status_payload = {
        "ok": True,
        "attention_queue": {
            "items": [
                *non_gate_items,
                {"goal_id": "late-gate", "waiting_on": "controller"},
            ]
        }
    }
    quota_payloads = {
        item["goal_id"]: {
            "ok": True,
            "goal_id": item["goal_id"],
            "user_todo_summary": {"open_count": 0},
            "interaction_contract": {"user_channel": {"action_required": False}},
        }
        for item in non_gate_items
    }
    quota_payloads["late-gate"] = controller_quota("late-gate")
    patch_manager_reads(
        monkeypatch,
        status_payload=status_payload,
        quota_payloads=quota_payloads,
    )

    payload = build_global_gates(tmp_path, limit=1)

    assert [gate["goal_id"] for gate in payload["gates"]] == ["late-gate"]


def test_global_gates_empty_payload_has_focused_public_contract(monkeypatch, tmp_path) -> None:
    calls = {"status": 0}

    def collect_status(**_kwargs):
        calls["status"] += 1
        return {"ok": True, "attention_queue": {"items": []}}

    monkeypatch.setattr(summary_all, "collect_status", collect_status)

    payload = build_global_gates(tmp_path)

    assert calls == {"status": 1}
    assert payload["gates"] == []
    assert payload["lanes"] == []
    assert payload["actions"] == []
    assert payload["generated_at"]
    assert payload["summary"]["source_surfaces"] == [
        "status attention queue",
        "quota should-run summaries",
        "active-state todo projections",
        "compact run-history projection consumed by status",
    ]
    assert "recent_progress" not in payload
    assert "risks" not in payload
    assert payload["boundary"] == summary_all.BOUNDARY


def test_global_gates_fails_closed_when_status_source_is_unhealthy(
    monkeypatch, tmp_path
) -> None:
    status_payload = {"ok": False, "attention_queue": {"items": []}}
    monkeypatch.setattr(summary_all, "collect_status", lambda **_: status_payload)

    payload = build_global_gates(tmp_path)

    assert payload["ok"] is False
    assert payload["error"] == "Global status source unavailable."
    assert payload["request"]["command"] == "/loopx-global-gates"
    assert "summary" not in payload
    assert "gates" not in payload
    assert "lanes" not in payload
    assert payload["boundary"] == summary_all.BOUNDARY


def test_global_gates_applies_limit_in_queue_order(monkeypatch, tmp_path) -> None:
    goal_ids = ["first-gate", "second-gate", "third-gate"]
    status_payload = {
        "ok": True,
        "attention_queue": {
            "items": [
                {"goal_id": goal_id, "waiting_on": "controller"} for goal_id in goal_ids
            ]
        }
    }
    patch_manager_reads(
        monkeypatch,
        status_payload=status_payload,
        quota_payloads={goal_id: controller_quota(goal_id) for goal_id in goal_ids},
    )

    payload = build_global_gates(tmp_path, limit=2)

    assert [gate["goal_id"] for gate in payload["gates"]] == goal_ids[:2]
    assert [lane["goal_id"] for lane in payload["lanes"]] == goal_ids[:2]
    assert all(action["requires_user_approval"] is False for action in payload["actions"])
    assert all(action["requires_maintainer_authority"] is False for action in payload["actions"])


def test_global_gates_error_redacts_paths_and_renderer_stays_focused(tmp_path) -> None:
    private_path = tmp_path / "private-state.json"

    error_payload = summary_all.build_global_gates_error(
        RuntimeError(f"failed to read {private_path}")
    )
    markdown = summary_all.render_global_gates_markdown(
        {
            "ok": True,
            "request": {"command": "/loopx-global-gates"},
            "summary": {"open_gate_count": 0},
            "gates": [],
            "boundary": summary_all.BOUNDARY,
        }
    )

    assert error_payload["ok"] is False
    assert error_payload["request"]["command"] == "/loopx-global-gates"
    assert str(private_path) not in error_payload["error"]
    assert "<local-path-redacted>" in error_payload["error"]
    assert error_payload["generated_at"]
    assert error_payload["boundary"] == summary_all.BOUNDARY
    assert "- none" in markdown
    assert "Recent Progress" not in markdown
    assert "Risks" not in markdown
    assert "## Lanes" not in markdown


def test_summary_all_resolves_registered_agent_for_unscoped_peer_v1_goal(
    monkeypatch,
    tmp_path,
) -> None:
    status_payload = {
        "ok": True,
        "attention_queue": {
            "items": [
                {
                    "goal_id": "peer-goal",
                    "status": "eligible",
                    "waiting_on": "codex",
                    "agent_lane_recommendation": {
                        "agent_id": "review-b",
                        "recommended_action": "Continue review-b queue.",
                    },
                }
            ]
        },
        "global_registry": {"findings": []},
        "run_history": {
            "goals": [
                {
                    "id": "peer-goal",
                    "coordination": {
                        "registered_agents": ["review-a", "review-b"],
                    },
                }
            ],
            "recent_runs": [],
        },
    }
    unscoped_quota = {
        "ok": True,
        "goal_id": "peer-goal",
        "state": "eligible",
        "should_run": False,
        "normal_delivery_allowed": False,
        "reason": (
            "coordination.registered_agents is configured for peer_v1, "
            "but quota should-run was called without --agent-id"
        ),
        "recommended_action": (
            "Regenerate each installed heartbeat with its registered --agent-id, "
            "then rerun quota should-run with the same identity."
        ),
        "heartbeat_recommendation": {
            "recommended_mode": "automation_prompt_upgrade",
        },
    }
    scoped_quota = {
        "ok": True,
        "goal_id": "peer-goal",
        "state": "eligible",
        "should_run": True,
        "normal_delivery_allowed": True,
        "agent_identity": {"agent_id": "review-b", "registered": True},
        "selected_todo": {
            "todo_id": "todo-review-b",
            "status": "open",
            "priority": "P1",
            "text": "Review exact PR queue.",
        },
        "agent_lane_next_action": {
            "todo_id": "todo-review-b",
            "status": "open",
            "agent_id": "review-b",
            "text": "Review exact PR queue.",
        },
        "recommended_action": "Review exact PR queue.",
    }

    def build_quota(_status, *, goal_id, agent_id=None):
        assert goal_id == "peer-goal"
        return unscoped_quota if agent_id is None else scoped_quota

    monkeypatch.setattr(summary_all, "collect_status", lambda **_: status_payload)
    monkeypatch.setattr(summary_all, "build_quota_should_run", build_quota)

    payload = _collect_daily_summary(tmp_path)

    assert len(payload["lanes"]) == 1
    assert payload["lanes"][0]["agent_id"] == "review-b"
    assert payload["lanes"][0]["top_todo_id"] == "todo-review-b"
    assert payload["lanes"][0]["next_safe_action"] == "Review exact PR queue."


def test_summary_all_and_global_gates_preserve_scoped_user_gate_alongside_runnable_peer_lane(
    monkeypatch,
    tmp_path,
) -> None:
    agents = [f"agent-{idx}" for idx in range(1, 10)]
    status_payload = {
        "ok": True,
        "attention_queue": {
            "items": [
                {
                    "goal_id": "peer-mixed-goal",
                    "status": "eligible",
                    "waiting_on": "user",
                    "agent_lane_recommendation": {
                        "agent_id": "agent-1",
                        "recommended_action": "Run agent-1 delivery.",
                    },
                }
            ]
        },
        "global_registry": {"findings": []},
        "run_history": {
            "goals": [
                {
                    "id": "peer-mixed-goal",
                    "coordination": {
                        "registered_agents": agents,
                    },
                }
            ],
            "recent_runs": [],
        },
    }
    unscoped_quota = {
        "ok": True,
        "goal_id": "peer-mixed-goal",
        "state": "eligible",
        "should_run": False,
        "normal_delivery_allowed": False,
    }
    runnable_lane_quota = {
        "ok": True,
        "goal_id": "peer-mixed-goal",
        "state": "eligible",
        "should_run": True,
        "normal_delivery_allowed": True,
        "agent_identity": {"agent_id": "agent-1", "registered": True},
        "selected_todo": {
            "todo_id": "todo-agent-1",
            "status": "open",
            "priority": "P1",
            "text": "Run agent-1 delivery.",
        },
        "agent_lane_next_action": {
            "todo_id": "todo-agent-1",
            "status": "open",
            "agent_id": "agent-1",
            "text": "Run agent-1 delivery.",
        },
        "recommended_action": "Run agent-1 delivery.",
    }
    gated_ninth_quota = {
        "ok": True,
        "goal_id": "peer-mixed-goal",
        "state": "operator_gate",
        "should_run": False,
        "normal_delivery_allowed": False,
        "agent_identity": {"agent_id": "agent-9", "registered": True},
        "gate_id": "gate-agent-9",
        "user_todo_summary": {
            "open_count": 1,
            "first_open_items": [
                {
                    "todo_id": "user-gate-9",
                    "task_class": "user_gate",
                    "text": "Approve agent-9 schema migration?",
                }
            ],
            "gate_open_items": [
                {
                    "todo_id": "user-gate-9",
                    "task_class": "user_gate",
                    "text": "Approve agent-9 schema migration?",
                }
            ],
        },
        "interaction_contract": {
            "user_channel": {
                "action_required": True,
                "question": "Approve agent-9 schema migration?",
            }
        },
        "recommended_action": "Wait for user approval on agent-9.",
    }

    def build_quota(_status, *, goal_id, agent_id=None):
        assert goal_id == "peer-mixed-goal"
        if agent_id is None:
            return unscoped_quota
        if agent_id == "agent-1":
            return runnable_lane_quota
        if agent_id == "agent-9":
            return gated_ninth_quota
        return {
            "ok": True,
            "goal_id": "peer-mixed-goal",
            "state": "eligible",
            "should_run": False,
            "normal_delivery_allowed": False,
            "agent_identity": {"agent_id": agent_id, "registered": True},
        }

    monkeypatch.setattr(summary_all, "collect_status", lambda **_: status_payload)
    monkeypatch.setattr(summary_all, "build_quota_should_run", build_quota)

    summary_payload = _collect_daily_summary(tmp_path)
    gates_payload = build_global_gates(tmp_path)

    assert len(summary_payload["lanes"]) == 1
    assert summary_payload["lanes"][0]["agent_id"] == "agent-1"
    assert summary_payload["lanes"][0]["top_todo_id"] == "todo-agent-1"
    assert len(summary_payload["gates"]) == 1
    assert summary_payload["gates"][0]["gate_id"] == "gate-agent-9"
    assert (
        summary_payload["gates"][0]["question"]
        == "Approve agent-9 schema migration?"
    )
    assert len(gates_payload["gates"]) == 1
    assert gates_payload["gates"][0]["gate_id"] == "gate-agent-9"


@pytest.mark.parametrize("origin", [
    {},
    {"source": "active_state", "status": "active_state_user_gate", "gate_id": "distinct-decision"},
])
@pytest.mark.parametrize("command", ["global-summary", "global-gates"])
def test_foreign_todo_counts_preserve_an_independent_decision_through_native_projection(
    monkeypatch, tmp_path, origin, command,
):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    question = "Confirm independent recovery?"
    status = {"ok": True, "attention_queue": {"items": [
        {"goal_id": "synthetic", "waiting_on": "controller"},
    ]}, "global_registry": {"findings": []}, "run_history": {"recent_runs": []}}
    quota = {**origin, "ok": True, "agent_identity": {"agent_id": "peer-a"},
             "interaction_contract": {"user_channel": {"action_required": True, "question": question}},
             "user_todo_summary": {"agent_scope_filter": {
                 "agent_id": "peer-a", "current_agent_blocking_open_count": 0,
                 "other_agent_scoped_open_count": 1,
             }}}
    before = json.dumps([status, quota], sort_keys=True)
    monkeypatch.setattr(summary_all, "collect_status", lambda **_: status)
    monkeypatch.setattr(summary_all, "build_quota_should_run", lambda *_, **__: quota)
    kwargs = {"registry_path": tmp_path / "registry.json", "runtime_root_override": None,
              "agent_id": "peer-a", "limit": 8}
    result = (summary_all.build_summary_all(**kwargs, time_range="24h")
              if command == "global-summary" else summary_all.build_global_gates(**kwargs))
    assert result["summary"]["open_gate_count"] == 1
    assert result["gates"][0]["question"] == question
    assert json.dumps([status, quota], sort_keys=True) == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mixed", [False, True], ids=["ninth-worker", "worker-and-peer-gate"])
@pytest.mark.parametrize("extra_gate", [False, True], ids=["original-gates", "another-peer-gate"])
def test_real_peer_manager_reads_preserve_work_gates_and_authority(
    tmp_path, monkeypatch, provider, reverse, mixed, extra_gate,
):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project = tmp_path / "synthetic project"
    project.mkdir()
    state, runtime = project / "state.md", tmp_path / "runtime"
    runtime.mkdir()
    registry = global_registry_path(runtime)
    goal = "synthetic-peer-manager"
    worker = "agent-1" if mixed else "agent-9"
    gate = (
        "- [ ] Approve synthetic peer output?\n"
        "  <!-- loopx:todo todo_id=todo_peer_gate status=open task_class=user_gate "
        "blocks_agent=agent-9 unblocks_todo_id=todo_held -->\n"
    ) if mixed else ""
    held = (
        "- [ ] Verify held peer output.\n"
        "  <!-- loopx:todo todo_id=todo_held status=open task_class=advancement_task "
        "claimed_by=agent-9 action_kind=verify task_domain=validation -->\n"
    ) if mixed else ""
    if extra_gate:
        gate += (
            "- [ ] Approve another peer output?\n"
            "  <!-- loopx:todo todo_id=todo_other_gate status=open task_class=user_gate "
            "blocks_agent=agent-2 unblocks_todo_id=todo_other_held -->\n"
        )
        held += (
            "- [ ] Verify another held peer output.\n"
            "  <!-- loopx:todo todo_id=todo_other_held status=open task_class=advancement_task "
            "claimed_by=agent-2 action_kind=verify task_domain=validation -->\n"
        )
    state.write_text(
        "---\nstatus: active\nobjective: Read synthetic peer work without executing it.\n---\n"
        "# Synthetic Goal\n\n## Objective\n\nRead synthetic peer work without executing it.\n"
        "\n## Operating Contract\n\n- Read-only synthetic qualification.\n"
        "\n## User Todo\n\n" + gate + "\n## Agent Todo\n\n"
        "- [ ] Verify runnable synthetic output.\n"
        f"  <!-- loopx:todo todo_id=todo_ready status=open task_class=advancement_task "
        f"claimed_by={worker} action_kind=verify task_domain=validation -->\n" + held
        + "\n## Completed Work Archive\n"
    )
    agents = [f"agent-{i}" for i in range(1, 10)]
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": goal, "repo": str(project), "state_file": state.name, "status": "active",
        "objective": "Read synthetic peer work without executing it.", "domain": "test",
        "adapter": {"kind": "read_only_project_map_v0", "status": "connected-read-only"},
        "coordination": {"agent_model": "peer_v1", "registered_agents": agents[::-1] if reverse else agents},
    }]}))
    initialize_canonical_source_fixture(runtime, goal, state_path=state, provider=provider)
    repo = Path(__file__).resolve().parents[1]
    prefix = [sys.executable, "-m", "loopx.cli", "--registry", str(registry),
              "--runtime-root", str(runtime), "--format", "json"]

    def read(*args):
        result = subprocess.run([*prefix, *args], cwd=repo, text=True, capture_output=True,
                                env={**os.environ, "LOOPX_USAGE_PING": "0"}, timeout=45)
        assert result.returncode == 0, result.stdout + result.stderr
        payload = json.loads(result.stdout)
        assert payload["ok"] is True
        return payload

    before = read("todo", "list", "--goal-id", goal)
    source_bytes, registry_bytes = state.read_bytes(), registry.read_bytes()
    todos = read("global-todos")
    summary = read("global-summary")
    gates = read("global-gates")
    assert "todo_ready" in {row["todo_id"] for row in todos["groups"]["runnable"]}
    assert len(summary["lanes"]) == 1
    assert summary["lanes"][0]["agent_id"] == worker
    assert summary["lanes"][0]["top_todo_id"] == "todo_ready"
    assert summary["summary"]["open_gate_count"] == gates["summary"]["open_gate_count"] == int(mixed) + int(extra_gate)
    if mixed:
        original_gate = next(row for row in gates["gates"] if row["blocks"] == ["todo_held"])
        assert "Approve synthetic peer output?" in original_gate["question"]
        explicit = read("global-gates", "--agent-id", "agent-1")
        assert explicit["gates"] == []
    if extra_gate:
        other_gate = next(row for row in gates["gates"] if row["blocks"] == ["todo_other_held"])
        assert "Approve another peer output?" in other_gate["question"]
    after = read("todo", "list", "--goal-id", goal)
    assert before["todos"] == after["todos"]
    assert before["authority_read"] == after["authority_read"]
    assert state.read_bytes() == source_bytes and registry.read_bytes() == registry_bytes
    for payload in (todos, summary, gates):
        assert str(tmp_path) not in json.dumps(payload)


def test_global_summary_and_gates_compact_oversized_source_payloads(
    monkeypatch,
    tmp_path,
) -> None:
    heavy_blob = "x" * 1_100_000
    agents = [f"worker-{idx}" for idx in range(1, 9)]
    status_payload = {
        "ok": True,
        "heavy_unused_projection": [heavy_blob for _ in range(6)],
        "attention_queue": {
            "items": [
                {
                    "goal_id": "heavy-goal",
                    "status": "eligible",
                    "waiting_on": "user",
                    "recommended_action": "Run worker-1 slice.",
                    "archived_debug_payload": heavy_blob,
                }
            ]
        },
        "global_registry": {"findings": []},
        "run_history": {
            "goals": [
                {
                    "id": "heavy-goal",
                    "coordination": {"registered_agents": agents},
                    "raw_snapshot": heavy_blob,
                }
            ],
            "recent_runs": [
                {
                    "goal_id": "heavy-goal",
                    "generated_at": "2099-01-01T00:00:00Z",
                    "classification": "productive_turn",
                    "recommended_action": "Continue slice.",
                    "verbose_trace": heavy_blob,
                }
            ],
        },
    }

    def build_quota(_status, *, goal_id, agent_id=None):
        assert goal_id == "heavy-goal"
        if agent_id is None:
            return {
                "ok": True,
                "goal_id": "heavy-goal",
                "state": "eligible",
                "normal_delivery_allowed": False,
                "unused_envelope": heavy_blob,
            }
        if agent_id == "worker-1":
            return {
                "ok": True,
                "goal_id": "heavy-goal",
                "state": "eligible",
                "normal_delivery_allowed": True,
                "agent_identity": {"agent_id": "worker-1"},
                "selected_todo": {
                    "todo_id": "todo_worker_1",
                    "status": "open",
                    "priority": "P1",
                    "text": "Ship bounded RPC fix.",
                    "extra_notes": heavy_blob,
                },
                "agent_lane_next_action": {
                    "todo_id": "todo_worker_1",
                    "status": "open",
                    "agent_id": "worker-1",
                    "text": "Ship bounded RPC fix.",
                    "extra_notes": heavy_blob,
                },
                "recommended_action": "Ship bounded RPC fix.",
                "unused_context": heavy_blob,
            }
        if agent_id == "worker-2":
            return {
                "ok": True,
                "goal_id": "heavy-goal",
                "state": "operator_gate",
                "normal_delivery_allowed": False,
                "agent_identity": {"agent_id": "worker-2"},
                "gate_id": "gate_worker_2",
                "user_todo_summary": {
                    "open_count": 1,
                    "gate_open_items": [
                        {
                            "todo_id": "todo_gate_2",
                            "task_class": "user_gate",
                            "text": "Approve synthetic migration?",
                            "extra_notes": heavy_blob,
                        }
                    ],
                },
                "interaction_contract": {
                    "user_channel": {
                        "action_required": True,
                        "question": "Approve synthetic migration?",
                    },
                    "large_replan_context": heavy_blob,
                },
            }
        return {
            "ok": True,
            "goal_id": "heavy-goal",
            "state": "eligible",
            "normal_delivery_allowed": False,
            "agent_identity": {"agent_id": agent_id},
            "unused_context": heavy_blob,
        }

    assert len(json.dumps(status_payload)) > MAX_REQUEST_BYTES
    monkeypatch.setattr(summary_all, "collect_status", lambda **_: status_payload)
    monkeypatch.setattr(summary_all, "build_quota_should_run", build_quota)

    summary_payload = _collect_daily_summary(tmp_path)
    gates_payload = summary_all.build_global_gates(
        registry_path=tmp_path / "registry.json",
        runtime_root_override=None,
        agent_id=None,
        limit=5,
    )

    assert summary_payload["ok"] is True
    assert len(summary_payload["lanes"]) == 1
    assert summary_payload["lanes"][0]["top_todo_id"] == "todo_worker_1"
    assert summary_payload["summary"]["open_gate_count"] == 1
    assert gates_payload["ok"] is True
    assert gates_payload["summary"]["open_gate_count"] == 1
    assert gates_payload["gates"][0]["question"] == "Approve synthetic migration?"


def test_global_gates_preserves_healthy_gates_across_scoped_status_failure(
    monkeypatch, tmp_path
) -> None:
    diagnostic = contract_error_diagnostic(
        code="canonical_authority_required",
        message="cold: canonical Todo contract unavailable",
        goal_id="cold",
    )
    status_payload = {
        "ok": False,
        "global_registry": {"available": True, "ok": True, "global_goal_count": 2},
        "contract": {"ok": False, **contract_error_views([diagnostic])},
        "run_history": {
            "goals": [
                {"id": "ready", "registry_member": True},
                {"id": "cold", "registry_member": True},
            ]
        },
        "attention_queue": {
            "items": [
                {"goal_id": "loopx-contract", "waiting_on": "controller"},
                {"goal_id": "cold", "waiting_on": "controller"},
                {"goal_id": "ready", "waiting_on": "controller"},
            ]
        },
    }
    quota_calls: list[tuple[str, str | None]] = []

    def fake_quota(_status, *, goal_id, agent_id):
        quota_calls.append((goal_id, agent_id))
        assert goal_id == "ready"
        return controller_quota("ready")

    monkeypatch.setattr(summary_all, "collect_status", lambda **_: status_payload)
    monkeypatch.setattr(summary_all, "build_quota_should_run", fake_quota)

    payload = build_global_gates(tmp_path)

    assert payload["ok"] is True
    assert quota_calls == [("ready", None)]
    assert [gate["goal_id"] for gate in payload["gates"]] == ["ready"]
    envelope = payload["projection_envelope"]
    assert envelope["complete"] is False
    assert envelope["alert"] is True
    assert envelope["coverage"]["expected_count"] == 2
    assert envelope["coverage"]["included_count"] == 1
    assert envelope["coverage"]["omitted"] == [
        {"reason": "status_unavailable", "count": 1, "refs": ["cold"]}
    ]
    quota_source = next(
        row for row in envelope["sources"] if row["source_id"] == "goal_quota"
    )
    assert (quota_source["read_status"], quota_source["item_count"], quota_source["unreadable_count"]) == (
        "read",
        1,
        1,
    )
    assert "🔴" in summary_all.render_global_gates_markdown(payload)


@pytest.mark.parametrize(
    "failure",
    ["global_contract", "unknown_goal", "registry", "all_goals_failed", "empty_eligible_queue"],
)
def test_global_gates_keeps_unverified_or_empty_scoped_failure_unavailable(
    monkeypatch, tmp_path, failure
) -> None:
    diagnostics = [
        contract_error_diagnostic(
            code="canonical_authority_required",
            message="Unavailable canonical source.",
            goal_id="unknown" if failure == "unknown_goal" else "cold",
        )
    ]
    if failure == "global_contract":
        diagnostics.append(
            contract_error_diagnostic(
                code="registry_contract", message="Global contract failed."
            )
        )
    elif failure == "all_goals_failed":
        diagnostics.append(
            contract_error_diagnostic(
                code="canonical_authority_required",
                message="Unavailable canonical source.",
                goal_id="ready",
            )
        )
    queue_items = (
        [{"goal_id": "loopx-contract", "waiting_on": "controller"}]
        if failure == "empty_eligible_queue"
        else [
            {"goal_id": "loopx-contract", "waiting_on": "controller"},
            {"goal_id": "ready", "waiting_on": "controller"},
        ]
    )
    status_payload = {
        "ok": False,
        "global_registry": {"available": True, "ok": failure != "registry", "global_goal_count": 2},
        "contract": {"ok": False, **contract_error_views(diagnostics)},
        "run_history": {
            "goals": [
                {"id": "ready", "registry_member": True},
                {"id": "cold", "registry_member": True},
            ]
        },
        "attention_queue": {"items": queue_items},
    }
    quota_calls: list[str] = []
    monkeypatch.setattr(summary_all, "collect_status", lambda **_: status_payload)
    monkeypatch.setattr(
        summary_all,
        "build_quota_should_run",
        lambda _status, *, goal_id, agent_id: quota_calls.append(goal_id) or controller_quota(goal_id),
    )

    payload = build_global_gates(tmp_path)

    assert payload["ok"] is False
    assert payload["error"] == "Global status source unavailable."
    assert "gates" not in payload
    assert quota_calls == []


def test_global_gates_scoped_failure_with_unmatched_agent_returns_empty_ok(
    monkeypatch, tmp_path
) -> None:
    diagnostic = contract_error_diagnostic(
        code="canonical_authority_required",
        message="cold: canonical Todo contract unavailable",
        goal_id="cold",
    )
    status_payload = {
        "ok": False,
        "global_registry": {"available": True, "ok": True, "global_goal_count": 2},
        "contract": {"ok": False, **contract_error_views([diagnostic])},
        "run_history": {
            "goals": [
                {"id": "ready", "registry_member": True},
                {"id": "cold", "registry_member": True},
            ]
        },
        "attention_queue": {"items": [{"goal_id": "ready", "waiting_on": "codex"}]},
    }
    monkeypatch.setattr(summary_all, "collect_status", lambda **_: status_payload)
    monkeypatch.setattr(
        summary_all,
        "build_quota_should_run",
        lambda _status, *, goal_id, agent_id: {
            "ok": False,
            "goal_id": goal_id,
            "error_code": "QUOTA_AGENT_NOT_REGISTERED",
            "state": "blocked_validation",
        },
    )

    payload = build_global_gates(tmp_path, agent_id="other-agent")

    assert payload["ok"] is True
    assert payload["gates"] == []
    assert payload["projection_envelope"]["complete"] is False
    assert payload["projection_envelope"]["coverage"]["omitted"] == [
        {"reason": "status_unavailable", "count": 1, "refs": ["cold"]}
    ]

#!/usr/bin/env python3
"""Smoke-test quota delivery with coordination-only write scopes."""

from __future__ import annotations

import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from loopx.boundary_authority import build_checkpointed_boundary_authority_entry  # noqa: E402
from loopx.control_plane.testing.quota_fixtures import (  # noqa: E402
    quota_status_payload,
    quota_todo_item,
    quota_todo_summary,
)
from loopx.quota import build_quota_should_run, render_quota_should_run_markdown  # noqa: E402
from loopx.status import project_asset_todo_summary  # noqa: E402
from loopx.control_plane.todos.contract import format_todo_metadata_line, parse_todo_metadata_line  # noqa: E402


GOAL_ID = "action-scope-guard-fixture"
TODO_TEXT = "Patch the runner adapter after the checkpointed owner decision is projected."


def status_payload(
    *,
    allowed_scopes: list[str],
    checkpointed_boundary_authority: list[dict] | None = None,
    todos: list[dict] | None = None,
) -> dict:
    todo_items = todos or [
        quota_todo_item(
            todo_id="todo_required_scope",
            text=TODO_TEXT,
            action_kind="implement",
            required_write_scopes=["runners/openviking/**"],
        )
    ]
    agent_todos = quota_todo_summary(todo_items, role="agent")
    return quota_status_payload(
        goal_id=GOAL_ID,
        status="active",
        recommended_action=(
            "Execute the first runnable agent todo."
        ),
        agent_todos=agent_todos,
        source="latest_run",
        registry_status="active",
        coordination={
            "write_scope": allowed_scopes,
            "checkpointed_boundary_authority": checkpointed_boundary_authority or [],
        },
        latest_runs=[],
        goal_extra={
            "adapter_kind": "fixture_adapter_v0",
            "adapter_status": "connected",
        },
    )


def assert_required_write_scope_metadata_roundtrip() -> None:
    metadata_line = format_todo_metadata_line(
        todo_id="todo_scope123",
        status="open",
        task_class="advancement_task",
        action_kind="implement",
        required_write_scopes=["runners/openviking/**", "docs/**"],
    )
    assert metadata_line is not None
    parsed = parse_todo_metadata_line(metadata_line)
    assert parsed is not None, metadata_line
    assert parsed["required_write_scopes"] == ["runners/openviking/**", "docs/**"], parsed
    group = quota_todo_summary(
        [
            {
                "index": 1,
                "done": False,
                "text": TODO_TEXT,
                **parsed,
            }
        ],
        role="agent",
    )
    assert group is not None, group
    first = group["first_executable_items"][0]
    assert first["required_write_scopes"] == ["runners/openviking/**", "docs/**"], first
    asset_summary = project_asset_todo_summary(group)
    assert asset_summary is not None, group
    assert asset_summary["items"][0]["required_write_scopes"] == [
        "runners/openviking/**",
        "docs/**",
    ], asset_summary


def assert_delivery_independent_of_scope() -> None:
    for scopes in ([], ["docs/**"], ["runners/**", "docs/**"]):
        payload = build_quota_should_run(status_payload(allowed_scopes=scopes), goal_id=GOAL_ID)
        assert payload["should_run"] is True, payload
        assert payload["normal_delivery_allowed"] is True, payload
        assert payload["self_repair_allowed"] is False, payload
        assert payload["effective_action"] == "normal_run", payload
        assert "boundary_projection_gap" not in payload, payload
        assert payload["goal_boundary"].get("write_scope", []) == scopes, payload
        assert "boundary_missing_write_scopes" not in render_quota_should_run_markdown(payload)


def assert_blocked_candidate_does_not_trigger_boundary_repair() -> None:
    blocked_auto_research = {
        "index": 1,
        "done": False,
        "status": "open",
        "text": "Validate auto-research live evidence after the capability exists.",
        "task_class": "advancement_task",
        "action_kind": "validate_auto_research_live_bootstrap_hypothesis",
        "required_capabilities": ["auto_research_frontier"],
        "required_write_scopes": ["successor_todos", "grounding_refs"],
    }
    runnable_skillsbench = {
        "index": 2,
        "done": False,
        "status": "open",
        "text": "Rerun the SkillsBench reverse-tunnel app-server Goal batch.",
        "task_class": "advancement_task",
        "action_kind": "skillsbench_reverse_tunnel_batch_continuation",
        "required_write_scopes": ["scripts/**", "docs/**", "examples/**"],
        "target_capabilities": ["skillsbench_reverse_tunnel_batch"],
    }
    payload = build_quota_should_run(
        status_payload(
            allowed_scopes=["scripts/**", "docs/**", "examples/**"],
            todos=[blocked_auto_research, runnable_skillsbench],
        ),
        goal_id=GOAL_ID,
    )
    assert payload["should_run"] is True, payload
    assert payload["normal_delivery_allowed"] is True, payload
    assert payload["effective_action"] == "normal_run", payload
    assert "boundary_projection_gap" not in payload, payload
    gate = payload["capability_gate"]
    assert gate["action"] == "run", gate
    assert gate["blocked_candidates"][0]["action_kind"] == (
        "validate_auto_research_live_bootstrap_hypothesis"
    ), gate
    assert gate["runnable_candidates"][0]["action_kind"] == (
        "skillsbench_reverse_tunnel_batch_continuation"
    ), gate


def assert_checkpointed_authority_compiles_into_goal_boundary() -> None:
    authority = build_checkpointed_boundary_authority_entry(
        write_scopes=["runners/**"],
        source="operator_gate_resume_contract_v0:fixture",
        decision_id="gate-fixture-1",
        recorded_at="2026-06-17T00:00:00+00:00",
    )
    payload = build_quota_should_run(
        status_payload(
            allowed_scopes=["docs/**"],
            checkpointed_boundary_authority=[authority],
        ),
        goal_id=GOAL_ID,
    )
    assert payload["should_run"] is True, payload
    assert payload["normal_delivery_allowed"] is True, payload
    assert payload["effective_action"] == "normal_run", payload
    boundary = payload["goal_boundary"]
    assert boundary["write_scope"] == ["docs/**", "runners/**"], boundary
    assert boundary["checkpointed_boundary_authority"]["active_count"] == 1, boundary
    assert boundary["checkpointed_boundary_authority"]["active_write_scope"] == ["runners/**"], boundary
    assert "boundary_projection_gap" not in payload, payload


def assert_expired_scope_stays_inactive() -> None:
    expired_authority = build_checkpointed_boundary_authority_entry(
        write_scopes=["runners/**"],
        source="operator_gate_resume_contract_v0:expired-fixture",
        decision_id="gate-expired-1",
        recorded_at="2026-06-17T00:00:00+00:00",
        expires_at="2000-01-01T00:00:00+00:00",
    )
    payload = build_quota_should_run(
        status_payload(
            allowed_scopes=["docs/**"],
            checkpointed_boundary_authority=[expired_authority],
        ),
        goal_id=GOAL_ID,
    )
    assert payload["normal_delivery_allowed"] is True, payload
    assert "boundary_projection_gap" not in payload
    assert payload["goal_boundary"]["write_scope"] == ["docs/**"]
    assert payload["goal_boundary"]["checkpointed_boundary_authority"]["inactive_count"] == 1


def main() -> int:
    assert_required_write_scope_metadata_roundtrip()
    assert_delivery_independent_of_scope()
    assert_blocked_candidate_does_not_trigger_boundary_repair()
    assert_checkpointed_authority_compiles_into_goal_boundary()
    assert_expired_scope_stays_inactive()
    print("quota-action-scope-guard-smoke ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

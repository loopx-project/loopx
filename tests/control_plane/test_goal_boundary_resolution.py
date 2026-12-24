from __future__ import annotations

import subprocess
from datetime import datetime, timezone

import pytest

from loopx.boundary_authority import (
    CHECKPOINTED_BOUNDARY_AUTHORITY_SCHEMA_VERSION,
    build_checkpointed_boundary_authority_entry,
    checkpointed_boundary_authority_display_summary,
    checkpointed_boundary_authority_summary,
    normalize_checkpointed_boundary_authority_entries,
)
from loopx.capabilities.explore.harness_gate import resolve_explore_harness_gate
from loopx.control_plane.quota.goal_boundary import (
    declared_available_capabilities,
    goal_boundary,
)
from loopx.control_plane.quota.task_orchestration import (
    apply_task_orchestration_contract,
)


def test_goal_boundary_uses_registry_goal_for_scope_and_capability_projection() -> None:
    boundary = goal_boundary(
        {
            "adapter_kind": "project",
            "adapter_status": "connected",
            "available_capabilities": ["registry-root"],
            "coordination": {
                "write_scope": ["docs/**"],
                "available_capabilities": ["registry-coordination"],
                "requires_parent_approval": ["write", "", "publish"],
            },
            "project_asset": {
                "available_capabilities": ["registry-project-asset"],
            },
            "guards": ["stay public", ""],
        },
        item={
            "available_capabilities": ["item-root"],
            "coordination": {
                "write_scope": ["private-item/**"],
                "available_capabilities": ["item-coordination"],
            },
            "project_asset": {
                "available_capabilities": ["item-project-asset"],
            },
        },
    )

    assert boundary is not None
    assert boundary["adapter"] == {
        "kind": "project",
        "status": "connected",
    }
    assert boundary["write_scope"] == ["docs/**"]
    assert boundary["available_capabilities"] == [
        "registry_root",
        "registry_coordination",
        "registry_project_asset",
    ]
    assert "requires_parent_approval" not in boundary
    assert boundary["guards"] == ["stay public"]
    assert "peer_task_coordination" not in boundary


def test_legacy_parent_approval_never_changes_effective_authority() -> None:
    for scope in ([], ["docs/**"]):
        coordination = {"write_scope": scope}
        goal = {"coordination": coordination, "guards": ["No external publication."]}
        expected = goal_boundary(goal)
        assert expected and expected["write_scope"] == scope
        for legacy in (None, [], ["publish"], ["custom", "write"], "publish",
                       ["write", "publish", "production-action"]):
            assert goal_boundary({**goal, "coordination": {
                **coordination, "requires_parent_approval": legacy,
            }}) == expected


def test_goal_boundary_projects_only_explicit_valid_peer_coordinator() -> None:
    boundary = goal_boundary(
        {
            "coordination": {
                "registered_agents": ["codex-alpha", "codex-beta"],
                "peer_task_coordination": {
                    "coordinator_agent_id": "codex-alpha",
                },
            },
        }
    )

    assert boundary is not None
    assert boundary["peer_task_coordination"] == {
        "enabled": True,
        "coordinator_agent_id": "codex-alpha",
    }

    invalid = goal_boundary(
        {
            "coordination": {
                "peer_task_coordination": {
                    "coordinator_agent_id": "../../private",
                },
            },
        }
    )
    assert invalid is None


def test_goal_boundary_projects_credential_free_repository_identity(
    tmp_path,
) -> None:
    project = tmp_path / "repo"
    project.mkdir()
    subprocess.run(["git", "init", str(project)], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(project),
            "remote",
            "add",
            "origin",
            "https://github.com/owner/loopx.git",
        ],
        check=True,
        capture_output=True,
    )

    boundary = goal_boundary(
        {
            "id": "repository-boundary-fixture",
            "repo": str(project),
            "spawn_policy": {
                "mode": "multi_subagent",
                "allowed": True,
                "max_children": 2,
            },
        }
    )

    assert boundary is not None
    assert boundary["task_repository"] == "git:github.com/owner/loopx"

    summary = {
        "items": [
            {
                "todo_id": "todo_primary",
                "status": "open",
                "task_class": "advancement_task",
                "action_kind": "inspect",
                "task_domain": "code",
                "text": "Inspect the primary lane.",
            },
            {
                "todo_id": "todo_same_repo",
                "status": "open",
                "task_class": "advancement_task",
                "action_kind": "inspect",
                "task_domain": "code",
                "task_repository": "git:github.com/owner/loopx",
                "text": "Inspect the same repository.",
            },
            {
                "todo_id": "todo_other_repo",
                "status": "open",
                "task_class": "advancement_task",
                "action_kind": "inspect",
                "task_domain": "code",
                "task_repository": "git:github.com/owner/private",
                "text": "Inspect another repository.",
            },
        ]
    }
    contract, _work_lane = apply_task_orchestration_contract(
        fallback_work_lane_contract={"lane": "advancement_task"},
        goal_boundary=boundary,
        agent_identity={
            "agent_id": "codex-fixture",
            "registered_agents": ["codex-fixture"],
        },
        agent_todo_summary=summary,
        raw_agent_todo_summary=summary,
        available_capabilities=["subagent_spawn"],
    )

    assert contract is not None
    assert [lane["todo_id"] for lane in contract["eligible_child_lanes"]] == [
        "todo_same_repo"
    ]
    assert contract["blocked_lanes"] == [
        {
            "todo_id": "todo_other_repo",
            "task_domain": "code",
            "reason_codes": ["task_repository_not_allowed"],
        }
    ]


def test_goal_boundary_requires_boolean_spawn_authority() -> None:
    for authority_key in ("allowed", "spawn_allowed"):
        boundary = goal_boundary(
            {
                "spawn_policy": {
                    authority_key: "false",
                    "max_children": 2,
                    "explore_harness": {"enabled": True},
                }
            }
        )

        assert boundary is not None
        assert boundary["orchestration"] == {
            "mode": "default",
            "spawn_allowed": False,
            "max_children": 2,
            "explore_harness": {"enabled": True},
        }
        gate = resolve_explore_harness_gate(
            boundary["orchestration"],
            requested_width=2,
            max_lanes=8,
            max_lanes_label="max_worker_lanes",
        )
        assert gate["state"] == "analysis_only"
        assert gate["reason"] == "spawn_not_allowed_by_goal_boundary"


def test_goal_boundary_appends_only_active_checkpointed_write_scopes() -> None:
    active = build_checkpointed_boundary_authority_entry(
        write_scopes=["tests/**", "loopx/**"],
        source="operator_gate_resume_contract_v0:active",
        recorded_at="2026-07-01T00:00:00+00:00",
    )
    expired = build_checkpointed_boundary_authority_entry(
        write_scopes=["runners/**"],
        source="operator_gate_resume_contract_v0:expired",
        recorded_at="2026-07-01T00:00:00+00:00",
        expires_at="2000-01-01T00:00:00+00:00",
    )

    boundary = goal_boundary(
        {
            "coordination": {
                "write_scope": ["docs/**", "tests/**", "docs/**"],
                "checkpointed_boundary_authority": [active, expired],
            }
        }
    )

    assert boundary is not None
    assert boundary["write_scope"] == ["docs/**", "tests/**", "loopx/**"]
    authority = boundary["checkpointed_boundary_authority"]
    assert authority["active_count"] == 1
    assert authority["inactive_count"] == 1
    assert authority["active_write_scope"] == ["tests/**", "loopx/**"]


def test_cba_folds_internally_without_cross_folding_against_goal_write_scope() -> None:
    active_broad = build_checkpointed_boundary_authority_entry(
        write_scopes=["docs/**"],
        source="operator_gate_resume_contract_v0:active",
        recorded_at="2026-07-01T00:00:00+00:00",
    )
    active_nested = build_checkpointed_boundary_authority_entry(
        write_scopes=["docs/guide/intro.md", "tests/unit/**"],
        source="operator_gate_resume_contract_v0:active-nested",
        recorded_at="2026-07-01T00:00:00+00:00",
    )
    boundary = goal_boundary(
        {
            "coordination": {
                "write_scope": ["**"],
                "checkpointed_boundary_authority": [active_broad, active_nested],
            }
        }
    )

    assert boundary is not None
    assert boundary["write_scope"] == ["**"]
    authority = boundary["checkpointed_boundary_authority"]
    assert authority["active_write_scope"] == ["docs/**", "tests/unit/**"]


@pytest.mark.parametrize("field", ["expires_at", "fresh_until"])
@pytest.mark.parametrize("value", [
    "not-an-iso-timestamp", "2026-02-30T00:00:00Z", 0, 20990101, False, [], {},
    "0001-01-01T00:00:00+01:00",
])
def test_checkpointed_authority_rejects_malformed_expiration(field, value) -> None:
    entry = {
        "status": "active", "decision": "approve",
        "write_scope": ["worker/**"], "source": "operator-test",
        "recorded_at": "2026-01-01T00:00:00Z", field: value,
    }
    normalized, = normalize_checkpointed_boundary_authority_entries(
        [entry], now=datetime(2026, 10, 5, tzinfo=timezone.utc),
    )
    assert normalized["active"] is False
    assert normalized["inactive_reasons"] == ["invalid_expires_at"]
    assert normalized["freshness"] == "invalid"
    boundary = goal_boundary({"coordination": {"checkpointed_boundary_authority": [entry]}})
    assert boundary.get("write_scope", []) == []
    assert boundary["checkpointed_boundary_authority"]["active_count"] == 0


@pytest.mark.parametrize("expiration", [
    {}, {"expires_at": None}, {"expires_at": ""}, {"expires_at": "  "},
    {"fresh_until": None}, {"fresh_until": ""},
    {"fresh_until": "2099-01-01T00:00:00Z"},
    {"expires_at": "2099-01-01T00:00:00Z", "fresh_until": "invalid-alias"},
])
def test_checkpointed_authority_preserves_optional_expiration_and_precedence(expiration) -> None:
    entry = {
        "status": "active", "decision": "approve",
        "write_scope": ["worker/**"], "source": "operator-test",
        "recorded_at": "2026-01-01T00:00:00Z", **expiration,
    }
    normalized, = normalize_checkpointed_boundary_authority_entries(
        [entry], now=datetime(2026, 10, 5, tzinfo=timezone.utc),
    )
    assert normalized["active"] is True
    assert normalized["freshness"] == "fresh"


def test_checkpointed_authority_does_not_replace_invalid_primary_expiry_with_alias() -> None:
    normalized, = normalize_checkpointed_boundary_authority_entries([{
        "status": "active", "decision": "approve",
        "write_scope": ["worker/**"], "source": "operator-test",
        "recorded_at": "2026-01-01T00:00:00Z", "expires_at": "invalid",
        "fresh_until": "2099-01-01T00:00:00Z",
    }])
    assert normalized["active"] is False
    assert normalized["inactive_reasons"] == ["invalid_expires_at"]


@pytest.mark.parametrize(
    ("overrides", "expected_status", "expected_decision", "expected_reasons"),
    [
        ({"status": "active"}, "active", "defer", ["decision_not_approved"]),
        ({"status": "active", "decision": ""}, "active", "defer", ["decision_not_approved"]),
        ({"status": "active", "decision": "   "}, "active", "defer", ["decision_not_approved"]),
        ({"decision": "approve"}, "inactive", "approve", ["inactive_status"]),
        ({"status": "", "decision": "approve"}, "inactive", "approve", ["inactive_status"]),
        ({"status": "   ", "decision": "approve"}, "inactive", "approve", ["inactive_status"]),
        ({}, "inactive", "defer", ["inactive_status", "decision_not_approved"]),
    ],
)
def test_checkpointed_authority_fails_closed_when_decision_or_status_missing(
    overrides: dict[str, object],
    expected_status: str,
    expected_decision: str,
    expected_reasons: list[str],
) -> None:
    entry = {
        "write_scope": ["worker/**"],
        "source": "operator-test",
        "recorded_at": "2026-01-01T00:00:00Z",
        **overrides,
    }
    normalized, = normalize_checkpointed_boundary_authority_entries(
        [entry], now=datetime(2026, 10, 5, tzinfo=timezone.utc),
    )
    assert normalized["status"] == expected_status
    assert normalized["decision"] == expected_decision
    assert normalized["active"] is False
    assert normalized["inactive_reasons"] == expected_reasons
    boundary = goal_boundary({"coordination": {"checkpointed_boundary_authority": [entry]}})
    assert boundary is not None
    assert boundary.get("write_scope", []) == []
    assert boundary["checkpointed_boundary_authority"]["active_count"] == 0
    assert boundary["checkpointed_boundary_authority"]["active_write_scope"] == []


def test_checkpointed_authority_supports_explicit_operator_decision_alias() -> None:
    normalized, = normalize_checkpointed_boundary_authority_entries([{
        "status": "approved",
        "operator_decision": "approve",
        "write_scope": ["worker/**"],
        "source": "operator-test",
        "recorded_at": "2026-01-01T00:00:00Z",
    }])
    assert normalized["active"] is True
    assert normalized["decision"] == "approve"
    assert normalized["status"] == "approved"


def test_compact_boundary_authority_summary_never_becomes_authority() -> None:
    compact = {
        "schema_version": CHECKPOINTED_BOUNDARY_AUTHORITY_SCHEMA_VERSION,
        "active_count": 1,
        "inactive_count": 0,
        "active_write_scope": ["**"],
    }
    coordination = {"checkpointed_boundary_authority": compact}
    assert checkpointed_boundary_authority_summary(coordination) is None
    assert checkpointed_boundary_authority_display_summary(coordination) == compact
    boundary = goal_boundary({"coordination": coordination})
    assert boundary is None or boundary.get("write_scope", []) == []
    assert boundary is None or "checkpointed_boundary_authority" not in boundary


def test_build_checkpointed_boundary_authority_entry_rejects_blank_status() -> None:
    with pytest.raises(ValueError, match="boundary authority status is required"):
        build_checkpointed_boundary_authority_entry(
            write_scopes=["docs/**"],
            source="operator-test",
            status="   ",
        )


def test_declared_available_capabilities_preserves_layer_order_and_deduplicates() -> None:
    assert declared_available_capabilities(
        {
            "available_capabilities": ["root", "shared"],
            "coordination": {
                "available_capabilities": ["coordination", "shared"],
            },
            "project_asset": {
                "available_capabilities": ["project-asset", "root"],
            },
        }
    ) == [
        "root",
        "shared",
        "coordination",
        "project_asset",
    ]

from pathlib import Path
from typing import Any

import pytest

import loopx.global_todos as global_todos
from loopx.control_plane.goals.contract_health import (
    contract_error_diagnostic,
    contract_error_views,
)


def build_payload(
    tmp_path: Path,
    *,
    agent_id: str | None = None,
    limit: int = 8,
) -> dict[str, object]:
    return global_todos.build_global_todos(
        registry_path=tmp_path / "registry.json",
        runtime_root_override=None,
        agent_id=agent_id,
        limit=limit,
    )


def patch_manager_reads(
    monkeypatch,
    *,
    status: dict[str, Any],
    quotas: dict[str, dict[str, Any] | Exception],
) -> dict[str, Any]:
    calls: dict[str, Any] = {"status": 0, "quota": []}

    def collect_status(**_kwargs):
        calls["status"] += 1
        return status

    def build_quota(status_payload, *, goal_id, agent_id=None):
        assert status_payload is status
        calls["quota"].append((goal_id, agent_id))
        quota = quotas[goal_id]
        if isinstance(quota, Exception):
            raise quota
        return quota

    monkeypatch.setattr(global_todos, "collect_status", collect_status)
    monkeypatch.setattr(global_todos, "build_quota_should_run", build_quota)
    return calls


def status_for(*goal_ids: str) -> dict[str, Any]:
    return {
        "ok": True,
        "attention_queue": {
            "items": [{"goal_id": goal_id} for goal_id in goal_ids],
        },
    }


def runnable_quota(
    goal_id: str,
    todo_id: str,
    *,
    priority: str = "P1",
    action_kind: str = "deliver_change",
    agent_id: str | None = None,
) -> dict[str, Any]:
    quota: dict[str, Any] = {
        "ok": True,
        "goal_id": goal_id,
        "normal_delivery_allowed": True,
        "selected_todo": {
            "todo_id": todo_id,
            "status": "open",
            "priority": priority,
            "text": f"Work on {todo_id}",
            "action_kind": action_kind,
        },
        "agent_todo_summary": {"items": []},
        "recommended_action": "Continue the selected quota-authorized todo.",
    }
    if agent_id:
        quota["agent_identity"] = {"agent_id": agent_id, "registered": True}
    return quota


def test_empty_global_todos_has_focused_public_contract(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        global_todos,
        "collect_status",
        lambda **_: {"ok": True, "attention_queue": {"items": []}},
    )

    payload = build_payload(tmp_path)

    assert payload["ok"] is True
    assert payload["request"] == {
        "schema_version": "global_manager_command_request_v0",
        "command": "/loopx-global-todos",
        "legacy_aliases": ["/loop-global-todos"],
        "cli_command": "loopx global-todos",
        "include": ["runnable", "blocked", "deferred_ready", "review"],
        "privacy_mode": "public_safe_summary",
        "dry_run": True,
    }
    assert payload["summary"]["matched_todo_count"] == 0
    assert payload["summary"]["returned_todo_count"] == 0
    assert payload["summary"]["truncated"] is False
    assert payload["groups"] == {
        "runnable": [],
        "deferred_ready": [],
        "blocked": [],
        "review": [],
    }
    assert payload["todos"] == []
    assert payload["source_warnings"] == []
    assert payload["boundary"]["absolute_paths_recorded"] is False


def test_global_todos_fails_closed_when_status_is_unhealthy(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        global_todos,
        "collect_status",
        lambda **_: {"ok": False, "attention_queue": {"items": []}},
    )

    payload = build_payload(tmp_path)

    assert payload["ok"] is False
    assert payload["error"] == "Global status source unavailable."
    assert "summary" not in payload
    assert "todos" not in payload


def test_global_todos_error_redacts_local_paths(tmp_path) -> None:
    payload = global_todos.build_global_todos_error(
        RuntimeError(f"cannot read {tmp_path}/private/registry.json")
    )

    assert payload["ok"] is False
    assert str(tmp_path) not in payload["error"]
    assert "<local-path-redacted>" in payload["error"]


@pytest.mark.parametrize("failure", ["global_contract", "unknown_goal", "registry"])
def test_global_todos_keeps_unverified_scope_unavailable(monkeypatch, tmp_path, failure) -> None:
    diagnostic = contract_error_diagnostic(code="canonical_authority_required",
        message="Unavailable canonical source.", goal_id="unknown" if failure == "unknown_goal" else "cold")
    diagnostics = [diagnostic]
    if failure == "global_contract":
        diagnostics.append(contract_error_diagnostic(code="registry_contract", message="Global contract failed."))
    status = {
        **status_for("ready"),
        "ok": False,
        "global_registry": {"available": True, "ok": failure != "registry"},
        "contract": {"ok": False, **contract_error_views(diagnostics)},
        "run_history": {"goals": [
            {"id": "ready", "registry_member": True},
            {"id": "cold", "registry_member": True},
        ]},
    }
    calls = patch_manager_reads(monkeypatch, status=status, quotas={})

    payload = build_payload(tmp_path)

    assert payload["ok"] is False
    assert "todos" not in payload
    assert calls == {"status": 1, "quota": []}


def test_global_todos_error_survives_projection_runtime_failure(monkeypatch) -> None:
    monkeypatch.setattr(
        global_todos,
        "seal_projection_envelope",
        lambda **_: (_ for _ in ()).throw(RuntimeError("runtime unavailable")),
    )

    payload = global_todos.build_global_todos_error("status unavailable")

    assert payload["ok"] is False
    assert "projection_envelope" not in payload
    assert "no projection envelope" in global_todos.render_global_todos_markdown(
        payload
    )


def test_classifies_runnable_review_without_title_guessing(monkeypatch, tmp_path) -> None:
    quota = runnable_quota(
        "goal-review",
        "todo-review",
        action_kind="review_pr",
    )
    quota["selected_todo"]["text"] = "Inspect the public projection"
    patch_manager_reads(
        monkeypatch,
        status=status_for("goal-review"),
        quotas={"goal-review": quota},
    )

    payload = build_payload(tmp_path)

    todo = payload["todos"][0]
    assert todo["readiness"] == "runnable"
    assert todo["work_kind"] == "review"
    assert payload["groups"]["runnable"] == [todo]
    assert payload["groups"]["review"] == [todo]
    assert payload["summary"]["matched_todo_count"] == 1
    assert payload["summary"]["review_count"] == 1


def test_visible_open_todo_is_not_runnable_without_delivery_authority(
    monkeypatch,
    tmp_path,
) -> None:
    quota = runnable_quota("goal-visible", "todo-visible")
    quota["normal_delivery_allowed"] = False
    quota["agent_todo_summary"] = {
        "first_open_items": [quota["selected_todo"]],
    }
    patch_manager_reads(
        monkeypatch,
        status=status_for("goal-visible"),
        quotas={"goal-visible": quota},
    )

    payload = build_payload(tmp_path)

    assert payload["todos"] == []
    assert payload["groups"]["runnable"] == []


def test_classifies_formal_blocker_without_guessing_goal_gate(
    monkeypatch,
    tmp_path,
) -> None:
    linked = {
        "todo_id": "todo-blocked",
        "status": "open",
        "text": "Deploy the bounded change",
        "action_kind": "deploy_change",
    }
    plain = {
        "todo_id": "todo-plain",
        "status": "open",
        "text": "Continue ordinary work",
        "action_kind": "deliver_change",
    }
    quota = {
        "ok": True,
        "goal_id": "goal-blocked",
        "normal_delivery_allowed": False,
        "agent_todo_summary": {"items": [linked, plain]},
        "user_todo_summary": {
            "gate_open_items": [
                {
                    "todo_id": "gate-linked",
                    "task_class": "user_gate",
                    "action_kind": "approval",
                    "unblocks_todo_id": "todo-blocked",
                },
                {
                    "todo_id": "gate-goal",
                    "task_class": "user_gate",
                    "action_kind": "approval",
                },
            ]
        },
    }
    patch_manager_reads(
        monkeypatch,
        status=status_for("goal-blocked"),
        quotas={"goal-blocked": quota},
    )

    payload = build_payload(tmp_path)

    assert [todo["todo_id"] for todo in payload["todos"]] == ["todo-blocked"]
    assert payload["todos"][0]["readiness"] == "blocked"


def test_classifies_only_ready_deferred_items(monkeypatch, tmp_path) -> None:
    ready = {
        "todo_id": "todo-ready",
        "status": "deferred",
        "resume_ready": True,
        "text": "Resume ready work",
    }
    waiting = {
        "todo_id": "todo-waiting",
        "status": "deferred",
        "resume_ready": False,
        "text": "Keep waiting",
    }
    quota = {
        "ok": True,
        "goal_id": "goal-deferred",
        "normal_delivery_allowed": False,
        "agent_todo_summary": {"deferred_items": [ready, waiting]},
        "agent_scope_frontier": {"deferred_resume_candidates": [ready]},
    }
    patch_manager_reads(
        monkeypatch,
        status=status_for("goal-deferred"),
        quotas={"goal-deferred": quota},
    )

    payload = build_payload(tmp_path)

    assert [todo["todo_id"] for todo in payload["todos"]] == ["todo-ready"]
    assert payload["todos"][0]["readiness"] == "deferred_ready"


def test_review_classification_requires_exact_action_kind_token(
    monkeypatch,
    tmp_path,
) -> None:
    deliver = runnable_quota(
        "goal-deliver",
        "todo-deliver",
        action_kind="deliver_change",
    )
    deliver["selected_todo"]["title"] = "Review this change"
    preview = runnable_quota(
        "goal-preview",
        "todo-preview",
        action_kind="preview_asset",
    )
    patch_manager_reads(
        monkeypatch,
        status=status_for("goal-deliver", "goal-preview"),
        quotas={"goal-deliver": deliver, "goal-preview": preview},
    )

    payload = build_payload(tmp_path)

    assert [todo["work_kind"] for todo in payload["todos"]] == [
        "ordinary",
        "ordinary",
    ]
    assert payload["groups"]["review"] == []


def test_conflicting_projection_fails_closed_to_blocked_with_warning(
    monkeypatch,
    tmp_path,
) -> None:
    item = {
        "todo_id": "todo-conflict",
        "status": "deferred",
        "resume_ready": True,
        "text": "Contradictory item",
    }
    quota = runnable_quota("goal-conflict", "todo-conflict")
    quota["selected_todo"].update(item)
    quota["agent_todo_summary"] = {
        "blocker_items": [item],
        "deferred_resume_candidates": [item],
    }
    patch_manager_reads(
        monkeypatch,
        status=status_for("goal-conflict"),
        quotas={"goal-conflict": quota},
    )

    payload = build_payload(tmp_path)

    assert len(payload["todos"]) == 1
    assert payload["todos"][0]["readiness"] == "blocked"
    assert payload["source_warnings"][0]["reason_code"] == (
        "conflicting_readiness_projection"
    )


def test_deduplicates_and_sorts_before_applying_global_limit(
    monkeypatch,
    tmp_path,
) -> None:
    runnable_p1 = runnable_quota("goal-b", "todo-p1", priority="P1")
    runnable_p1["agent_todo_summary"] = {
        "items": [runnable_p1["selected_todo"]],
    }
    runnable_p0 = runnable_quota("goal-a", "todo-p0", priority="P0")
    runnable_unknown = runnable_quota(
        "goal-c",
        "todo-unknown",
        priority="urgent",
    )
    deferred = {
        "ok": True,
        "goal_id": "goal-d",
        "agent_todo_summary": {
            "deferred_resume_candidates": [
                {
                    "todo_id": "todo-deferred",
                    "status": "deferred",
                    "resume_ready": True,
                    "priority": "P0",
                }
            ]
        },
    }
    blocked = {
        "ok": True,
        "goal_id": "goal-e",
        "agent_todo_summary": {
            "blocker_items": [
                {"todo_id": "todo-blocked", "status": "blocked", "priority": "P0"}
            ]
        },
    }
    quotas = {
        "goal-b": runnable_p1,
        "goal-a": runnable_p0,
        "goal-c": runnable_unknown,
        "goal-d": deferred,
        "goal-e": blocked,
    }
    patch_manager_reads(
        monkeypatch,
        status=status_for(*quotas),
        quotas=quotas,
    )

    payload = build_payload(tmp_path, limit=4)

    assert [todo["todo_id"] for todo in payload["todos"]] == [
        "todo-p0",
        "todo-p1",
        "todo-unknown",
        "todo-deferred",
    ]
    assert payload["summary"]["matched_todo_count"] == 5
    assert payload["summary"]["returned_todo_count"] == 4
    assert payload["summary"]["runnable_count"] == 3
    assert payload["summary"]["deferred_ready_count"] == 1
    assert payload["summary"]["blocked_count"] == 1
    assert payload["summary"]["truncated"] is True
    assert payload["groups"]["blocked"] == []


def test_agent_scope_is_forwarded_and_filtered_before_limit(monkeypatch, tmp_path) -> None:
    excluded = runnable_quota(
        "goal-excluded",
        "todo-excluded",
        agent_id="other-agent",
    )
    included = runnable_quota(
        "goal-included",
        "todo-included",
        agent_id="agent-target",
    )
    calls = patch_manager_reads(
        monkeypatch,
        status=status_for("goal-excluded", "goal-included"),
        quotas={"goal-excluded": excluded, "goal-included": included},
    )

    payload = build_payload(tmp_path, agent_id="agent-target", limit=1)

    assert [todo["todo_id"] for todo in payload["todos"]] == ["todo-included"]
    assert calls["quota"] == [
        ("goal-excluded", "agent-target"),
        ("goal-included", "agent-target"),
    ]


def test_failed_goal_warns_without_hiding_healthy_goal(monkeypatch, tmp_path) -> None:
    calls = patch_manager_reads(
        monkeypatch,
        status=status_for("goal-broken", "goal-healthy"),
        quotas={
            "goal-broken": RuntimeError(f"cannot read {tmp_path}/private/state"),
            "goal-healthy": runnable_quota("goal-healthy", "todo-healthy"),
        },
    )

    payload = build_payload(tmp_path)

    assert calls["status"] == 1
    assert [todo["todo_id"] for todo in payload["todos"]] == ["todo-healthy"]
    assert payload["source_warnings"][0]["reason_code"] == "quota_unavailable"
    assert str(tmp_path) not in str(payload["source_warnings"])


def test_failed_quota_cannot_match_agent_scope(monkeypatch, tmp_path) -> None:
    patch_manager_reads(
        monkeypatch,
        status=status_for("goal-failed"),
        quotas={
            "goal-failed": {
                "ok": False,
                "agent_identity": {"agent_id": "agent-target"},
            }
        },
    )

    payload = build_payload(tmp_path, agent_id="agent-target")

    assert payload["todos"] == []
    assert payload["source_warnings"][0]["reason_code"] == "quota_unavailable"


def test_identity_less_candidates_warn_and_warning_output_is_bounded(
    monkeypatch,
    tmp_path,
) -> None:
    items = [
        {"status": "blocked", "text": f"Missing identity {index}"}
        for index in range(global_todos.SOURCE_WARNING_LIMIT + 2)
    ]
    quota = {
        "ok": True,
        "goal_id": "goal-missing",
        "agent_todo_summary": {"blocker_items": items},
    }
    patch_manager_reads(
        monkeypatch,
        status=status_for("goal-missing"),
        quotas={"goal-missing": quota},
    )

    payload = build_payload(tmp_path)

    assert payload["todos"] == []
    assert payload["summary"]["source_warning_count"] == 10
    assert len(payload["source_warnings"]) == global_todos.SOURCE_WARNING_LIMIT
    assert payload["source_warnings_truncated"] is True
    assert {
        warning["reason_code"] for warning in payload["source_warnings"]
    } == {"todo_identity_missing"}


def test_zero_and_negative_limits_normalize_to_one(monkeypatch, tmp_path) -> None:
    quotas = {
        "goal-a": runnable_quota("goal-a", "todo-a"),
        "goal-b": runnable_quota("goal-b", "todo-b"),
    }
    patch_manager_reads(
        monkeypatch,
        status=status_for(*quotas),
        quotas=quotas,
    )

    zero_payload = build_payload(tmp_path, limit=0)
    negative_payload = build_payload(tmp_path, limit=-4)

    assert zero_payload["summary"]["returned_todo_count"] == 1
    assert negative_payload["summary"]["returned_todo_count"] == 1


def test_goal_scan_truncation_is_distinct_from_result_truncation(
    monkeypatch,
    tmp_path,
) -> None:
    goal_ids = [f"goal-{index:02d}" for index in range(41)]
    calls = patch_manager_reads(
        monkeypatch,
        status=status_for(*goal_ids),
        quotas={
            goal_id: {"ok": True, "goal_id": goal_id, "agent_todo_summary": {}}
            for goal_id in goal_ids
        },
    )

    payload = build_payload(tmp_path, limit=1)

    assert len(calls["quota"]) == 40
    assert payload["summary"]["goal_scan_limit"] == 40
    assert payload["summary"]["goal_scan_truncated"] is True
    assert payload["summary"]["truncated"] is False


def test_public_boundaries_are_fresh_per_payload(monkeypatch, tmp_path) -> None:
    patch_manager_reads(
        monkeypatch,
        status=status_for(),
        quotas={},
    )

    first = build_payload(tmp_path)
    second = build_payload(tmp_path)
    first["boundary"]["absolute_paths_recorded"] = True

    assert second["boundary"]["absolute_paths_recorded"] is False


def test_global_todos_markdown_is_focused_and_marks_review_overlap(
    monkeypatch,
    tmp_path,
) -> None:
    runnable = runnable_quota(
        "goal-run",
        "todo-review",
        action_kind="review_pr",
    )
    deferred = {
        "ok": True,
        "goal_id": "goal-deferred",
        "agent_todo_summary": {
            "deferred_resume_candidates": [
                {
                    "todo_id": "todo-deferred",
                    "status": "deferred",
                    "resume_ready": True,
                }
            ]
        },
    }
    blocked = {
        "ok": True,
        "goal_id": "goal-blocked",
        "agent_todo_summary": {
            "blocker_items": [
                {"todo_id": "todo-blocked", "status": "blocked"}
            ]
        },
    }
    quotas = {
        "goal-run": runnable,
        "goal-deferred": deferred,
        "goal-blocked": blocked,
    }
    patch_manager_reads(
        monkeypatch,
        status=status_for(*quotas),
        quotas=quotas,
    )

    payload = build_payload(tmp_path)
    markdown = global_todos.render_global_todos_markdown(payload)

    assert "# LoopX Global Todos" in markdown
    assert "`/loopx-global-todos`" in markdown
    assert "## Runnable" in markdown
    assert "## Deferred Ready" in markdown
    assert "## Blocked" in markdown
    assert "## Review" in markdown
    assert "Review is an overlapping work-kind facet" in markdown
    assert "Recent Progress" not in markdown
    assert "Risks" not in markdown
    assert str(tmp_path) not in markdown


def test_global_todos_error_markdown_stays_public_safe(tmp_path) -> None:
    payload = global_todos.build_global_todos_error(
        RuntimeError(f"cannot read {tmp_path}/private/state")
    )

    markdown = global_todos.render_global_todos_markdown(payload)

    assert "Global Todos Unavailable" in markdown
    assert str(tmp_path) not in markdown
    assert "<local-path-redacted>" in markdown


def test_unscoped_peer_v1_goal_fans_out_across_registered_agents_and_matches_owner_actions(
    monkeypatch,
    tmp_path,
) -> None:
    status = {
        "ok": True,
        "attention_queue": {
            "items": [{"goal_id": "goal-peer"}],
        },
        "run_history": {
            "goals": [
                {
                    "id": "goal-peer",
                    "coordination": {
                        "registered_agents": ["review-a", "product-engineer"],
                    },
                }
            ]
        },
    }
    deferred_item = {
        "todo_id": "todo-deferred-product",
        "status": "deferred",
        "resume_ready": True,
        "priority": "P1",
        "text": "Deferred work for product-engineer",
        "claimed_by": "product-engineer",
        "action_kind": "implement",
    }
    unscoped_quota = {
        "ok": True,
        "goal_id": "goal-peer",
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
        "agent_todo_summary": {
            "deferred_resume_candidates": [deferred_item],
        },
    }
    review_quota = runnable_quota(
        "goal-peer",
        "todo-runnable-review",
        priority="P1",
        action_kind="review_pr",
        agent_id="review-a",
    )
    review_quota["recommended_action"] = "Review exact PR heads."
    review_quota["agent_todo_summary"] = {
        "deferred_resume_candidates": [deferred_item],
    }
    product_quota = {
        "ok": True,
        "goal_id": "goal-peer",
        "normal_delivery_allowed": False,
        "agent_identity": {"agent_id": "product-engineer", "registered": True},
        "recommended_action": "Resume product-engineer deferred slice.",
        "agent_todo_summary": {
            "deferred_resume_candidates": [deferred_item],
        },
    }

    def build_quota(status_payload, *, goal_id, agent_id=None):
        assert status_payload is status
        assert goal_id == "goal-peer"
        if agent_id is None:
            return unscoped_quota
        if agent_id == "review-a":
            return review_quota
        if agent_id == "product-engineer":
            return product_quota
        raise AssertionError(f"unexpected agent_id {agent_id}")

    monkeypatch.setattr(global_todos, "collect_status", lambda **_: status)
    monkeypatch.setattr(global_todos, "build_quota_should_run", build_quota)

    payload = build_payload(tmp_path)

    assert payload["summary"]["runnable_count"] == 1
    assert payload["summary"]["deferred_ready_count"] == 1
    by_id = {todo["todo_id"]: todo for todo in payload["todos"]}
    assert by_id["todo-runnable-review"]["readiness"] == "runnable"
    assert (
        by_id["todo-runnable-review"]["next_safe_action"]
        == "Review exact PR heads."
    )
    assert by_id["todo-deferred-product"]["readiness"] == "deferred_ready"
    assert (
        by_id["todo-deferred-product"]["next_safe_action"]
        == "Resume product-engineer deferred slice."
    )


def test_agent_scope_skips_goals_where_agent_is_not_registered_without_warning(
    monkeypatch,
    tmp_path,
) -> None:
    patch_manager_reads(
        monkeypatch,
        status=status_for("goal-unregistered", "goal-registered"),
        quotas={
            "goal-unregistered": {
                "ok": False,
                "error": "agent_id='product-engineer' is not registered in the selected registry goal",
            },
            "goal-registered": runnable_quota(
                "goal-registered",
                "todo-registered",
                agent_id="product-engineer",
            ),
        },
    )

    payload = build_payload(tmp_path, agent_id="product-engineer")

    assert [todo["todo_id"] for todo in payload["todos"]] == ["todo-registered"]
    assert payload["source_warnings"] == []


def test_unscoped_peer_v1_goal_fans_out_past_eighth_registered_agent_and_records_lane_failures(
    monkeypatch,
    tmp_path,
) -> None:
    agents = [f"agent-{idx}" for idx in range(1, 10)]
    status = {
        "ok": True,
        "attention_queue": {
            "items": [{"goal_id": "goal-nine-agents"}],
        },
        "run_history": {
            "goals": [
                {
                    "id": "goal-nine-agents",
                    "coordination": {
                        "registered_agents": agents,
                    },
                }
            ]
        },
    }
    unscoped_quota = {
        "ok": True,
        "goal_id": "goal-nine-agents",
        "should_run": False,
        "normal_delivery_allowed": False,
    }
    ninth_quota = runnable_quota(
        "goal-nine-agents",
        "todo-agent-9",
        priority="P0",
        action_kind="implement",
        agent_id="agent-9",
    )

    def build_quota(_status_payload, *, goal_id, agent_id=None):
        assert goal_id == "goal-nine-agents"
        if agent_id is None:
            return unscoped_quota
        if agent_id == "agent-9":
            return ninth_quota
        if agent_id == "agent-2":
            return {"ok": False, "error": "lane-2 state corrupted"}
        return {
            "ok": True,
            "goal_id": "goal-nine-agents",
            "normal_delivery_allowed": False,
            "agent_identity": {"agent_id": agent_id, "registered": True},
        }

    monkeypatch.setattr(global_todos, "collect_status", lambda **_: status)
    monkeypatch.setattr(global_todos, "build_quota_should_run", build_quota)

    payload = build_payload(tmp_path)

    assert [todo["todo_id"] for todo in payload["todos"]] == ["todo-agent-9"]
    assert payload["summary"]["runnable_count"] == 1
    assert len(payload["source_warnings"]) == 1
    assert payload["source_warnings"][0]["reason_code"] == "quota_unavailable"
    assert (
        payload["projection_envelope"]["sources"][1]["unreadable_count"] == 1
    )


def test_peer_source_budget_preserves_complete_counts_before_display_limit(
    monkeypatch, tmp_path,
) -> None:
    agents = [f"agent-{index}" for index in range(1, 10)]
    goal = "source-budget-goal"
    status = {"ok": True, "attention_queue": {"items": [{"goal_id": goal}] * 2},
              "run_history": {"goals": [{"id": goal, "coordination": {
                  "registered_agents": [*agents, agents[0]],
              }}]}}
    reads = {"status": 0, "quota": []}

    def collect_status(**_kwargs):
        reads["status"] += 1
        return status

    def build_quota(source, *, goal_id, agent_id=None):
        assert source is status and goal_id == goal
        reads["quota"].append(agent_id)
        if agent_id is None:
            return {"ok": True, "goal_id": goal, "normal_delivery_allowed": False}
        return runnable_quota(goal, f"todo_{agent_id}", agent_id=agent_id)

    monkeypatch.setattr(global_todos, "collect_status", collect_status)
    monkeypatch.setattr(global_todos, "build_quota_should_run", build_quota)
    for limit in (1, 100):
        reads["status"], reads["quota"] = 0, []
        result = build_payload(tmp_path, limit=limit)
        assert result["summary"]["matched_todo_count"] == len(agents)
        assert result["summary"]["runnable_count"] == len(agents)
        assert len(result["todos"]) == min(limit, len(agents))
        assert reads["status"] == 1
        # The public budget is a ceiling: a future complete batch may use
        # fewer packets. Duplicate queue/roster entries cannot multiply reads.
        assert len(reads["quota"]) <= 1 + len(agents)
        scoped = [agent for agent in reads["quota"] if agent is not None]
        assert len(scoped) == len(set(scoped))

    reads["status"], reads["quota"] = 0, []
    result = build_payload(tmp_path, agent_id=agents[-1], limit=1)
    assert [row["todo_id"] for row in result["todos"]] == [f"todo_{agents[-1]}"]
    assert reads == {"status": 1, "quota": [agents[-1]]}


def test_unscoped_advancement_goal_classifies_first_executable_todo_as_runnable(
    monkeypatch,
    tmp_path,
) -> None:
    first = {
        "todo_id": "todo-exec-1",
        "status": "open",
        "priority": "P1",
        "text": "Advance first executable task",
        "action_kind": "deliver_change",
    }
    second = {
        "todo_id": "todo-exec-2",
        "status": "open",
        "priority": "P2",
        "text": "Secondary backlog task",
        "action_kind": "deliver_change",
    }
    unscoped_runnable = {
        "ok": True,
        "goal_id": "goal-unscoped",
        "normal_delivery_allowed": True,
        "work_lane_contract": {
            "lane": "advancement_task",
            "must_attempt_work": True,
        },
        "agent_todo_summary": {
            "first_executable_items": [first, second],
        },
        "recommended_action": "Advance the first executable agent todo.",
    }
    scoped_without_selection = {
        "ok": True,
        "goal_id": "goal-scoped-unselected",
        "normal_delivery_allowed": True,
        "agent_identity": {"agent_id": "agent-a", "registered": True},
        "work_lane_contract": {
            "lane": "advancement_task",
            "must_attempt_work": True,
        },
        "agent_todo_summary": {
            "first_executable_items": [{**first, "todo_id": "todo-scoped-leak"}],
        },
    }
    non_advancement_lane = {
        "ok": True,
        "goal_id": "goal-monitor-lane",
        "normal_delivery_allowed": True,
        "work_lane_contract": {
            "lane": "continuous_monitor",
            "must_attempt_work": True,
        },
        "agent_todo_summary": {
            "first_executable_items": [{**first, "todo_id": "todo-monitor-leak"}],
        },
    }
    denied = {
        "ok": True,
        "goal_id": "goal-denied",
        "normal_delivery_allowed": False,
        "work_lane_contract": {
            "lane": "advancement_task",
            "must_attempt_work": True,
        },
        "agent_todo_summary": {
            "first_executable_items": [{**first, "todo_id": "todo-denied-leak"}],
        },
    }
    quotas = {
        "goal-unscoped": unscoped_runnable,
        "goal-scoped-unselected": scoped_without_selection,
        "goal-monitor-lane": non_advancement_lane,
        "goal-denied": denied,
    }
    patch_manager_reads(
        monkeypatch,
        status=status_for(*quotas),
        quotas=quotas,
    )

    payload = build_payload(tmp_path)

    assert payload["ok"] is True
    assert [todo["todo_id"] for todo in payload["todos"]] == ["todo-exec-1"]
    assert payload["todos"][0]["goal_id"] == "goal-unscoped"
    assert payload["todos"][0]["readiness"] == "runnable"
    assert payload["summary"]["runnable_count"] == 1
    assert payload["summary"]["matched_todo_count"] == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_goal_projects_runnable_todo_end_to_end_via_cli(
    provider: str,
    tmp_path: Path,
) -> None:
    import json
    import os
    import subprocess
    import sys

    from loopx.control_plane.testing.canary_harness import (
        import_fixture_authority,
        project_state_path,
        write_fixture_registry,
    )

    home = tmp_path / "home"
    project = home / "project"
    runtime_root = home / "runtime"
    registry = project / ".loopx" / "registry.json"
    write_fixture_registry(
        project=project,
        runtime_root=runtime_root,
        registry_path=registry,
        goal_id="unscoped-goal",
        domain="synthetic",
        adapter_kind="generic_project_goal_v0",
        registered_agents=(),
        quota_allowed_slots=10,
    )
    state = project_state_path(project, "unscoped-goal")
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        "---\nstatus: active\nupdated_at: 2026-12-13T00:00:00+00:00\n---\n\n"
        "# Synthetic unscoped goal\n\n## Agent Todo\n\n"
        "- [ ] [P1] Advance first unscoped task.\n"
        "  <!-- loopx:todo todo_id=todo_unscoped_first status=open "
        "task_class=advancement_task -->\n\n"
        "- [ ] [P2] Follow up secondary unscoped task.\n"
        "  <!-- loopx:todo todo_id=todo_unscoped_second status=open "
        "task_class=advancement_task -->\n\n"
        "## User Todo\n",
        encoding="utf-8",
    )
    import_fixture_authority(registry, "unscoped-goal", provider=provider)

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "global-todos",
        ],
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)

    assert payload["ok"] is True
    assert payload["summary"]["runnable_count"] == 1
    assert payload["summary"]["matched_todo_count"] == 1
    assert [row["todo_id"] for row in payload["todos"]] == ["todo_unscoped_first"]
    assert payload["todos"][0]["goal_id"] == "unscoped-goal"
    assert payload["todos"][0]["readiness"] == "runnable"
    assert payload["groups"]["runnable"] == payload["todos"]

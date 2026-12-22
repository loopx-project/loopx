from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime

from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.effect_runtime import restart_effect_runtime
from loopx.quota import FOCUS_WAIT_REASON, build_quota_plan, build_quota_should_run


def _goal(goal_id: str, *, quota: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": goal_id,
        "registry_member": True,
        **({"quota": quota} if quota is not None else {}),
    }


def _status_payload(
    *,
    goal: dict[str, Any],
    attention: dict[str, Any],
) -> dict[str, Any]:
    return {
        "ok": True,
        "registry": None,
        "runtime_root": "/tmp/loopx-runtime",
        "goal_count": 1,
        "run_count": 0,
        "attention_queue": {"items": [attention]},
        "run_history": {"goals": [goal]},
    }


def _only_plan_item(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    plan = build_quota_plan(payload, mode="plan")
    populated_groups = [
        (state, items)
        for state, items in plan["groups"].items()
        if items
    ]
    assert len(populated_groups) == 1, plan
    state, items = populated_groups[0]
    assert len(items) == 1, plan
    return state, items[0]


def test_project_asset_quota_is_authoritative_over_focus_wait_markers() -> None:
    goal_id = "asset-quota"
    attention = {
        "goal_id": goal_id,
        "waiting_on": "codex",
        "lifecycle_phase": "focus_wait",
        "quota": {
            "compute": 0.8,
            "state": "eligible",
            "reason": "attention quota",
        },
        "project_asset": {
            "quota": {
                "compute": 0.4,
                "state": "eligible",
                "reason": "project asset quota",
            }
        },
    }

    state, item = _only_plan_item(
        _status_payload(goal=_goal(goal_id), attention=attention)
    )

    assert state == "eligible"
    assert item["quota"] == {
        "compute": 0.4,
        "state": "eligible",
        "reason": "project asset quota",
    }
    assert item["project_asset_source"] == "project_asset"


def test_attention_quota_receives_focus_wait_override() -> None:
    goal_id = "attention-quota"
    attention = {
        "goal_id": goal_id,
        "waiting_on": "codex",
        "lifecycle_flags": ["continuation_boundary"],
        "quota": {
            "compute": 0.8,
            "state": "eligible",
            "reason": "attention quota",
        },
    }

    state, item = _only_plan_item(
        _status_payload(goal=_goal(goal_id), attention=attention)
    )

    assert state == "focus_wait"
    assert item["quota"]["compute"] == 0.8
    assert item["quota"]["reason"] == FOCUS_WAIT_REASON
    assert item["quota"]["blocked_action_scope"] == "delivery_focus"
    assert item["quota"]["focus_wait"] is True


@pytest.mark.parametrize(
    "field",
    [
        "long_task_cadence_hint",
        "stale_latest_run_warning",
        "backlog_hygiene_warning",
        "completed_todo_archive_warning",
        "dreaming_proposal",
        "dreaming_lane_badge",
    ],
)
def test_quota_plan_keeps_attention_read_models_at_the_top_level(field: str) -> None:
    goal_id = f"attention-{field}"
    value = {"source": field}
    attention = {
        "goal_id": goal_id,
        "waiting_on": "codex",
        "quota": {"state": "eligible"},
        field: value,
        "project_asset": {field: {"source": "duplicate"}},
    }

    payload = _status_payload(goal=_goal(goal_id), attention=attention)
    _, item = _only_plan_item(payload)

    assert item[field] == value
    assert build_quota_should_run(payload, goal_id=goal_id)[field] == value


def test_goal_quota_projection_is_reused_without_recomputing_state() -> None:
    goal_id = "goal-quota"
    attention = {
        "goal_id": goal_id,
        "waiting_on": "codex",
        "severity": "info",
    }

    state, item = _only_plan_item(
        _status_payload(
            goal=_goal(
                goal_id,
                quota={
                    "compute": 0.3,
                    "window_hours": 2,
                    "slot_minutes": 10,
                    "spent_slots": 1,
                },
            ),
            attention=attention,
        )
    )

    assert state == "waiting"
    assert item["quota"] == {
        "compute": 0.3,
        "window_hours": 2,
        "slot_minutes": 10,
        "spent_slots": 1,
    }


def test_quota_status_fallback_runs_when_no_quota_projection_exists() -> None:
    goal_id = "default-quota"
    attention = {
        "goal_id": goal_id,
        "waiting_on": "codex",
        "severity": "info",
    }

    state, item = _only_plan_item(
        _status_payload(goal=_goal(goal_id), attention=attention)
    )

    assert state == "eligible"
    assert item["quota"]["compute"] == 1.0
    assert item["quota"]["allowed_slots"] == 1440
    assert item["quota"]["spent_slots"] == 0
    assert item["quota"]["reason"] == (
        "1 compute quota; eligible for the next automatic agent turn"
    )


def test_quota_decision_reads_one_registry_revision_and_refreshes_on_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "policy-revision"
    registry = tmp_path / "registry.json"
    payload = _status_payload(goal=_goal(goal_id), attention={
        "goal_id": goal_id, "waiting_on": "codex", "quota": {"state": "eligible"},
    })
    payload.update(registry=str(registry), runtime_root=str(tmp_path / "runtime"))

    def publish(scope: str) -> None:
        goal = {"id": goal_id, "repo": str(tmp_path), "coordination": {"write_scope": [scope]}}
        registry.write_text(json.dumps({"goals": [goal]}), encoding="utf-8")

    publish("docs")
    original_read = Path.read_bytes
    reads = 0

    def rotate(path: Path) -> bytes:
        nonlocal reads
        data = original_read(path)
        if path == registry:
            reads += 1
            publish("tests")
        return data

    monkeypatch.setattr(Path, "read_bytes", rotate)
    first = build_quota_should_run(payload, goal_id=goal_id)
    second = build_quota_should_run(payload, goal_id=goal_id)
    assert first["goal_boundary"]["write_scope"] == ["docs"]
    assert second["goal_boundary"]["write_scope"] == ["tests"]
    assert reads == 2


def test_quota_plan_preserves_explicit_empty_workspace_guard_policy_precedence() -> None:
    goal_id = "explicit-empty-workspace-policy"
    payload = _status_payload(
        goal={
            **_goal(goal_id),
            "workspace_guard_policy": {},
        },
        attention={
            "goal_id": goal_id,
            "waiting_on": "codex",
            "quota": {"state": "eligible"},
        },
    )
    payload["goals"] = [
        {
            "id": goal_id,
            "workspace_guard_policy": {"peer_independent_worktree_required": True},
        }
    ]

    state, item = _only_plan_item(payload)

    assert state == "eligible"
    assert "workspace_guard_policy" not in item
    plan = build_quota_plan(payload, mode="plan")
    assert plan["next_automatic_turn"] is not None
    assert "workspace_guard_policy" not in plan["next_automatic_turn"]


@pytest.mark.parametrize(
    ("status_name", "severity", "todo_source", "waiting_on"),
    [
        ("canonical_authority_required", "high", "unavailable", "user_or_controller"),
        ("retired_todo_event_source", "high", "unavailable", "user_or_controller"),
        ("registry_conflict", "high", None, "codex"),
        ("canonical_authority_required", "action", "unavailable", "user_or_controller"),
    ],
)
@pytest.mark.parametrize(
    "stale_goal_state",
    ["waiting", "eligible"],
)
def test_health_blocker_without_attention_quota_derives_blocked_health(
    status_name: str,
    severity: str,
    todo_source: str | None,
    waiting_on: str,
    stale_goal_state: str,
) -> None:
    goal_id = "health-blocked-goal"
    attention: dict[str, Any] = {
        "goal_id": goal_id,
        "status": status_name,
        "waiting_on": waiting_on,
        "severity": severity,
        "source": "active_state",
        "recommended_action": "repair goal health before retrying",
    }
    if todo_source is not None:
        attention["todo_source"] = todo_source
    payload = _status_payload(
        goal=_goal(
            goal_id,
            quota={
                "compute": 1.0,
                "window_hours": 24,
                "slot_minutes": 1,
                "allowed_slots": 1440,
                "spent_slots": 3,
                "state": stale_goal_state,
                "reason": "no active Codex-ready work is currently selected",
            },
        ),
        attention=attention,
    )

    plan = build_quota_plan(payload, mode="status")
    assert plan["summary"]["states"]["blocked_health"] == 1
    assert plan["summary"]["states"]["waiting"] == 0
    assert plan["summary"]["states"]["eligible"] == 0
    assert plan["next_automatic_turn"] is None
    item = plan["groups"]["blocked_health"][0]
    assert item["goal_id"] == goal_id
    assert item["quota"]["state"] == "blocked_health"
    assert item["quota"]["spent_slots"] == 3
    assert item["quota"]["reason"] == "health or contract blocker must clear before compute is spent"

    decision = build_quota_should_run(payload, goal_id=goal_id)
    assert decision["should_run"] is False
    assert decision["state"] == "blocked_health"


@pytest.mark.parametrize(
    ("goal_overrides", "expected_pause_cause"),
    [
        ({"activation_state": "stopped"}, "goal_stopped"),
        (
            {
                "quota": {
                    "compute": 0.0,
                    "window_hours": 24,
                    "slot_minutes": 1,
                    "allowed_slots": 0,
                    "spent_slots": 0,
                    "state": "paused",
                }
            },
            "compute_quota_zero",
        ),
    ],
)
def test_paused_goal_precedence_survives_health_blocker_attention(
    goal_overrides: dict[str, Any],
    expected_pause_cause: str,
) -> None:
    goal_id = "paused-health-blocked"
    goal = {**_goal(goal_id), **goal_overrides}
    attention = {
        "goal_id": goal_id,
        "status": "canonical_authority_required",
        "waiting_on": "user_or_controller",
        "severity": "high",
        "todo_source": "unavailable",
    }

    state, item = _only_plan_item(_status_payload(goal=goal, attention=attention))
    assert state == "paused"
    assert item["quota"]["state"] == "paused"
    assert item["quota"]["pause_cause"] == expected_pause_cause


def test_health_blocker_preserves_unreadable_ledger_diagnostics() -> None:
    goal_id = "unreadable-and-unmigrated"
    goal = _goal(
        goal_id,
        quota={
            "compute": 1.0,
            "window_hours": 24,
            "slot_minutes": 1,
            "allowed_slots": 1440,
            "spent_slots": 1,
            "state": "waiting",
            "unreadable_event_count": 2,
            "unreadable_event_reasons": ["artifact_missing"],
        },
    )
    attention = {
        "goal_id": goal_id,
        "status": "canonical_authority_required",
        "waiting_on": "user_or_controller",
        "severity": "high",
        "todo_source": "unavailable",
    }

    state, item = _only_plan_item(_status_payload(goal=goal, attention=attention))
    assert state == "blocked_health"
    assert item["quota"]["unreadable_event_count"] == 2
    assert item["quota"]["unreadable_event_reasons"] == ["artifact_missing"]


@pytest.mark.parametrize("contract_first", [True, False])
@pytest.mark.parametrize("blocked", [False, True])
def test_contract_alert_is_separate_from_same_named_goal(contract_first: bool, blocked: bool) -> None:
    goal_id = "loopx-contract"
    alert = {"goal_id": goal_id, "source": "contract", "severity": "high", "status": "contract_check_failed"}
    work = {"goal_id": goal_id, "source": "run_history", "waiting_on": "codex",
            "severity": "action", "status": "connected_without_run",
            "quota": {"compute": 1.0, "state": "eligible", "reason": "eligible"}}
    payload = _status_payload(goal=_goal(goal_id), attention=work)
    payload["ok"] = False
    items = payload["attention_queue"]["items"]
    items.insert(0 if contract_first else 1, alert)
    if blocked:
        items.append({"goal_id": goal_id, "source": "global_registry",
                      "severity": "high", "status": "registry_conflict"})
    plan = build_quota_plan(payload, mode="plan")
    assert plan["ok"] is False
    assert alert in plan["health_items"]
    [item] = plan["groups"]["blocked_health" if blocked else "eligible"]
    assert item["status"] == ("registry_conflict" if blocked else "connected_without_run")


def test_high_severity_health_item_is_not_overwritten_by_later_history_item() -> None:
    goal_id = "dual-attention-goal"
    payload = {
        "ok": False,
        "registry": None,
        "runtime_root": "/tmp/loopx-runtime",
        "goal_count": 1,
        "run_count": 1,
        "attention_queue": {
            "items": [
                {
                    "goal_id": goal_id,
                    "status": "registry_conflict",
                    "waiting_on": "codex",
                    "severity": "high",
                    "source": "global_registry",
                    "recommended_action": "resolve global registry conflict",
                },
                {
                    "goal_id": goal_id,
                    "status": "validated_progress",
                    "waiting_on": "codex",
                    "severity": "action",
                    "source": "latest_run",
                    "quota": {"compute": 1.0, "state": "eligible", "reason": "eligible"},
                },
            ]
        },
        "run_history": {
            "goals": [
                _goal(
                    goal_id,
                    quota={"compute": 1.0, "state": "waiting", "spent_slots": 0},
                )
            ]
        },
    }

    plan = build_quota_plan(payload, mode="plan")
    assert plan["summary"]["states"]["blocked_health"] == 1
    assert plan["summary"]["states"]["eligible"] == 0
    assert plan["next_automatic_turn"] is None
    assert plan["groups"]["blocked_health"][0]["status"] == "registry_conflict"


def test_non_high_warning_item_does_not_suppress_later_live_history_item() -> None:
    goal_id = "warning-plus-live-goal"
    payload = {
        "ok": True,
        "registry": None,
        "runtime_root": "/tmp/loopx-runtime",
        "goal_count": 1,
        "run_count": 1,
        "attention_queue": {
            "items": [
                {
                    "goal_id": goal_id,
                    "status": "registry_notice",
                    "waiting_on": "codex",
                    "severity": "action",
                    "source": "global_registry",
                },
                {
                    "goal_id": goal_id,
                    "status": "validated_progress",
                    "waiting_on": "codex",
                    "severity": "action",
                    "source": "latest_run",
                    "quota": {"compute": 1.0, "state": "eligible", "reason": "eligible"},
                },
            ]
        },
        "run_history": {"goals": [_goal(goal_id)]},
    }

    state, item = _only_plan_item(payload)
    assert state == "eligible"
    assert item["status"] == "validated_progress"


@pytest.mark.parametrize("quota_subcommand", ["status", "plan"])
def test_cli_quota_status_and_plan_classify_unmigrated_goal_as_blocked_health(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    quota_subcommand: str,
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    try:
        runtime = tmp_path / "runtime"
        canonical_state = tmp_path / "canonical.md"
        canonical_state.write_text("# Canonical Goal\n\n## Next Action\n\nShip feature.\n", encoding="utf-8")
        legacy_state = tmp_path / "legacy.md"
        legacy_state.write_text("# Legacy Goal\n\n## Agent Todo\n\n- [ ] Unmigrated work\n", encoding="utf-8")

        canonical_goal = {
            "id": "canonical-goal",
            "repo": str(tmp_path),
            "state_file": str(canonical_state),
            "domain": "software",
            "adapter": {"kind": "read_only_project_map_v0", "status": "connected"},
        }
        legacy_goal = {
            "id": "legacy-goal",
            "repo": str(tmp_path),
            "state_file": str(legacy_state),
            "domain": "software",
            "adapter": {"kind": "read_only_project_map_v0", "status": "connected"},
        }
        records = [
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_canonical_ready",
                "index": 1,
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Advance canonical goal",
                "priority": "P1",
                "archive_state": "active",
                "source_section": "Agent Todo",
            }
        ]
        initialize_canonical_authority(
            runtime,
            canonical_goal["id"],
            build_todo_runtime_shadow_projection(goal_id=canonical_goal["id"], todos=records),
            state_path=canonical_state,
            provider="sqlite",
        )
        registry = tmp_path / "registry.json"
        registry.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "common_runtime_root": str(runtime),
                    "goals": [canonical_goal, legacy_goal],
                }
            ),
            encoding="utf-8",
        )

        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "loopx.cli",
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "quota",
                quota_subcommand,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        payload = json.loads(proc.stdout)
        assert payload["mode"] == quota_subcommand
        assert payload["summary"]["registered_goals"] == 2
        assert payload["summary"]["states"]["blocked_health"] == 1
        assert payload["summary"]["states"]["waiting"] == 0
        assert payload["summary"]["states"]["eligible"] == 1
        assert [row["goal_id"] for row in payload["groups"]["blocked_health"]] == ["legacy-goal"]
        assert payload["groups"]["blocked_health"][0]["status"] == "canonical_authority_required"
        assert payload["groups"]["blocked_health"][0]["quota"]["state"] == "blocked_health"
        assert [row["goal_id"] for row in payload["groups"]["eligible"]] == ["canonical-goal"]
        assert payload["next_automatic_turn"]["goal_id"] == "canonical-goal"
    finally:
        restart_effect_runtime()


def test_quota_plan_rpc_count_is_independent_of_attention_page_size() -> None:
    from unittest.mock import patch

    from loopx.control_plane import effect_runtime

    row = {"goal_id": "g", "source": "run_history", "quota": {"state": "eligible"}}
    counts = []
    for size in (1, 10, 50):
        payload = _status_payload(goal=_goal("g"), attention=row)
        payload["attention_queue"]["items"].extend(
            {**row, "goal_id": f"other-{i}"} for i in range(1, size)
        )
        with patch.object(effect_runtime, "effect_runtime_request", wraps=effect_runtime.effect_runtime_request) as rpc:
            plan = build_quota_plan(payload, mode="plan")
        assert [item["goal_id"] for item in plan["groups"]["eligible"]] == ["g"]
        counts.append(rpc.call_count)
    assert counts == [1, 1, 1]


@pytest.mark.parametrize("mask", [[], [False, True], [0]])
def test_quota_plan_rejects_misaligned_or_untyped_attention_flags(monkeypatch, mask) -> None:
    from loopx.control_plane.status import diagnose_projection

    def classify(operation, payload):
        assert operation == "synthetic_contract_mask"
        assert payload == {"items": [{"goal_id": "g", "source": "run_history"}]}
        return {"synthetic": mask}

    monkeypatch.setattr(diagnose_projection, "_invoke_policy", classify)
    row = {"goal_id": "g", "source": "run_history", "quota": {"state": "eligible"}}
    with pytest.raises(RuntimeError, match="synthetic_contract_mask"):
        build_quota_plan(_status_payload(goal=_goal("g"), attention=row), mode="plan")

"""Regression tests for scoped contract health isolation and synthetic contract commands in loopx.diagnose."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from types import MappingProxyType

import pytest

from loopx import diagnose
from loopx.control_plane.status.diagnose_projection import plan_diagnosis, project_goals
from loopx.cli import main
from loopx.control_plane.goals.contract_health import (
    CONTRACT_ERROR_DIAGNOSTIC_SCHEMA_VERSION,
    contract_error_diagnostic,
)
from loopx.control_plane.testing.canary_harness import import_fixture_authority


def _scoped_status_payload(
    *,
    failing_diagnostics: list[dict[str, object]],
    registered_ids: tuple[str, ...] = ("bad-goal", "gate-goal", "work-goal"),
    raw_errors: list[str] | None = None,
    global_errors: list[str] | None = None,
    contract_ok: bool = False,
    global_registry: dict[str, object] | None = None,
) -> dict[str, object]:
    errors = (
        raw_errors
        if raw_errors is not None
        else [str(row.get("message") or "") for row in failing_diagnostics]
    )
    return {
        "ok": False,
        "runtime_root": "rt",
        "goal_count": len(registered_ids),
        "run_count": 1,
        "contract": {
            "ok": contract_ok,
            "errors": errors,
            "global_errors": global_errors or [],
            "error_diagnostics": failing_diagnostics,
            "warnings": [],
            "summary": {"errors": len(errors), "warnings": 0, "checks": 1},
        },
        "global_registry": (
            global_registry
            if global_registry is not None
            else {"available": True, "ok": True, "summary": {"high": 0}}
        ),
        "run_history": {
            "goals": [
                {"id": gid, "registry_member": True}
                for gid in registered_ids
            ]
        },
    }


def _failures(status):
    ids = plan_diagnosis(status, None, 5, 3)["failed_goals"]
    return ids


def _signal(*, status_payload, item, quota):
    rows, _ = project_goals(status_payload["ok"], _failures(status_payload), [{"item": item, "quota": quota}])
    return rows[0]["machine_signal"]


def test_scoped_contract_failure_preserves_healthy_sibling_machine_signals() -> None:
    diag = contract_error_diagnostic(
        code="canonical_authority_required",
        message="bad-goal: canonical Todo contract unavailable",
        goal_id="bad-goal",
    )
    status = MappingProxyType(_scoped_status_payload(failing_diagnostics=[diag]))

    assert _failures(status) == ["bad-goal"]

    assert (
        _signal(
            status_payload=status,
            item={"goal_id": "loopx-contract", "source": "contract"},
            quota={"ok": False, "goal_id": "loopx-contract", "state": "blocked_health"},
        )
        == "status_health_attention"
    )
    assert (
        _signal(
            status_payload=status,
            item={"goal_id": "bad-goal", "status": "canonical_authority_required"},
            quota={"ok": False, "goal_id": "bad-goal", "state": "waiting"},
        )
        == "status_health_attention"
    )
    assert (
        _signal(
            status_payload=status,
            item={"goal_id": "gate-goal", "status": "active_state_user_gate"},
            quota={"ok": True, "goal_id": "gate-goal", "action_required": True, "open_count": 1},
        )
        == "user_or_controller_attention"
    )
    assert (
        _signal(
            status_payload=status,
            item={"goal_id": "work-goal", "status": "active_state_agent_todo"},
            quota={"ok": True, "goal_id": "work-goal", "should_run": True, "normal_delivery_allowed": True},
        )
        == "agent_work_attention"
    )
    assert (
        _signal(
            status_payload=status,
            item={"goal_id": "work-goal", "status": "active_state_agent_todo"},
            quota={"ok": True, "goal_id": "work-goal", "self_repair_allowed": True},
        )
        == "self_repair_attention"
    )


def test_scoped_contract_failure_supports_multi_goal_scope() -> None:
    diag = contract_error_diagnostic(
        code="shared_goal_contract_error",
        message="bad-a and bad-b failed contract check",
        goal_ids=["bad-a", "bad-b"],
    )
    status = _scoped_status_payload(
        failing_diagnostics=[diag],
        registered_ids=("bad-a", "bad-b", "healthy-goal"),
    )
    assert _failures(status) == ["bad-a", "bad-b"]
    assert (
        _signal(
            status_payload=status,
            item={"goal_id": "bad-b", "status": "contract_error"},
            quota={"ok": True, "goal_id": "bad-b", "should_run": True},
        )
        == "status_health_attention"
    )
    assert (
        _signal(
            status_payload=status,
            item={"goal_id": "healthy-goal", "status": "active_state_agent_todo"},
            quota={"ok": True, "goal_id": "healthy-goal", "should_run": True},
        )
        == "agent_work_attention"
    )


@pytest.mark.parametrize(
    ("case_name", "status_payload"),
    [
        (
            "global_scope_diagnostic",
            _scoped_status_payload(
                failing_diagnostics=[
                    contract_error_diagnostic(code="registry_corrupt", message="global registry invalid")
                ]
            ),
        ),
        (
            "explicit_global_errors",
            _scoped_status_payload(
                failing_diagnostics=[
                    contract_error_diagnostic(code="err", message="bad-goal failed", goal_id="bad-goal")
                ],
                global_errors=["registry error"],
            ),
        ),
        (
            "missing_diagnostics",
            _scoped_status_payload(failing_diagnostics=[], raw_errors=["bad-goal failed"]),
        ),
        (
            "wrong_schema_version",
            _scoped_status_payload(
                failing_diagnostics=[
                    {
                        "schema_version": "legacy_v0",
                        "scope": "goal",
                        "goal_id": "bad-goal",
                        "message": "bad-goal failed",
                    }
                ]
            ),
        ),
        (
            "dropped_empty_message_diagnostic",
            _scoped_status_payload(
                failing_diagnostics=[
                    contract_error_diagnostic(code="err", message="bad-goal failed", goal_id="bad-goal"),
                    {
                        "schema_version": CONTRACT_ERROR_DIAGNOSTIC_SCHEMA_VERSION,
                        "scope": "goal",
                        "goal_id": "bad-goal",
                        "message": "   ",
                    },
                ],
                raw_errors=["bad-goal failed"],
            ),
        ),
        (
            "extra_untyped_contract_error",
            _scoped_status_payload(
                failing_diagnostics=[
                    contract_error_diagnostic(code="err", message="bad-goal failed", goal_id="bad-goal")
                ],
                raw_errors=["bad-goal failed", "extra raw error"],
            ),
        ),
        (
            "contract_ok_true_non_contract_failure",
            _scoped_status_payload(
                failing_diagnostics=[
                    contract_error_diagnostic(code="err", message="bad-goal failed", goal_id="bad-goal")
                ],
                contract_ok=True,
            ),
        ),
        (
            "global_registry_unhealthy",
            _scoped_status_payload(
                failing_diagnostics=[
                    contract_error_diagnostic(code="err", message="bad-goal failed", goal_id="bad-goal")
                ],
                global_registry={"available": True, "ok": False},
            ),
        ),
        (
            "global_registry_available_unknown_ok",
            _scoped_status_payload(
                failing_diagnostics=[
                    contract_error_diagnostic(code="err", message="bad-goal failed", goal_id="bad-goal")
                ],
                global_registry={"available": True, "ok": None},
            ),
        ),
        (
            "unregistered_failing_goal",
            _scoped_status_payload(
                failing_diagnostics=[
                    contract_error_diagnostic(code="err", message="ghost failed", goal_id="ghost-goal")
                ],
                registered_ids=("gate-goal", "work-goal"),
            ),
        ),
    ],
)
def test_unscoped_or_malformed_contract_failures_fail_closed(
    case_name: str,
    status_payload: dict[str, object],
) -> None:
    assert _failures(status_payload) is None, case_name
    assert (
        _signal(
            status_payload=status_payload,
            item={"goal_id": "work-goal", "status": "active_state_agent_todo"},
            quota={"ok": True, "goal_id": "work-goal", "should_run": True},
        )
        == "status_health_attention"
    ), case_name


def test_synthetic_contract_item_omits_goal_id_and_quota_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    status = {
        "ok": False,
        "run_history": {"goals": [{"id": "real-goal", "registry_member": True}]},
    }
    item = {
        "goal_id": "loopx-contract",
        "source": "contract",
        "status": "contract_check_failed",
        "waiting_on": "codex",
        "severity": "high",
        "recommended_action": "fix contract errors before advancing goal adapters",
    }
    status["attention_queue"] = {"items": [item]}
    monkeypatch.setattr(diagnose, "collect_status", lambda **kw: status)
    reads = []
    monkeypatch.setattr(diagnose, "build_quota_should_run", lambda *a, **kw: reads.append(kw["goal_id"]) or {"ok": True})
    def selected():
        return diagnose.collect_diagnosis(
            registry_path=registry, runtime_root_override=None, goal_id="loopx-contract", limit=5,
        )["selected"]
    packet = selected()
    assert not reads
    commands = packet["agent_commands"]
    assert isinstance(commands, list)
    assert len(commands) == 2
    parsed = [shlex.split(cmd) for cmd in commands]
    assert all("--goal-id" not in tokens for tokens in parsed)
    assert all("loopx-contract" not in tokens for tokens in parsed)
    assert all("quota" not in tokens and "history" not in tokens for tokens in parsed)
    assert any("diagnose" in tokens for tokens in parsed)
    assert any("status" in tokens for tokens in parsed)

    assert packet["source"] == "contract"

    # A real registered goal literally named loopx-contract has a non-contract source
    # and must keep its goal-scoped drill-down commands.
    real_goal_item = {
        "goal_id": "loopx-contract",
        "source": "run_history",
        "status": "active_state_agent_todo",
        "waiting_on": "codex",
        "severity": "action",
        "recommended_action": "deliver next slice",
    }
    status.update(ok=True, attention_queue={"items": [item, real_goal_item]})
    real_packet = selected()
    assert reads == ["loopx-contract"]
    assert real_packet["source"] == "run_history"
    real_commands = real_packet["agent_commands"]
    assert isinstance(real_commands, list)
    assert len(real_commands) == 4
    assert all("--goal-id loopx-contract" in cmd for cmd in real_commands)


def _write_goal_state(project: Path, goal_id: str, body: str) -> str:
    rel = f".loopx/goals/{goal_id}/ACTIVE_GOAL_STATE.md"
    path = project / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return rel


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_diagnose_cli_isolates_scoped_contract_failure_and_fixes_contract_commands(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    project = tmp_path / f"project-{provider}"
    runtime = tmp_path / f"runtime-{provider}"
    project.mkdir(parents=True)
    (project / "README.md").write_text("# Fixture\n", encoding="utf-8")

    unmigrated_rel = _write_goal_state(
        project,
        "legacy-unmigrated-goal",
        "---\nstatus: active\nupdated_at: 2026-01-01T00:00:00+00:00\n---\n\n"
        "# Legacy\n\n## Agent Todo\n\n- [ ] [P1] Pending legacy task.\n",
    )
    gate_rel = _write_goal_state(
        project,
        "healthy-gate-goal",
        "---\nstatus: active\nupdated_at: 2026-01-01T00:00:00+00:00\n---\n\n"
        "# Gate\n\n## User Todo\n\n"
        "- [ ] [P0] Confirm rollout gate.\n"
        "  <!-- loopx:todo todo_id=todo_gate_1 status=open task_class=user_gate "
        "action_kind=owner_decision priority=P0 -->\n",
    )
    work_rel = _write_goal_state(
        project,
        "healthy-work-goal",
        "---\nstatus: active\nupdated_at: 2026-01-01T00:00:00+00:00\n---\n\n"
        "# Work\n\n## Agent Todo\n\n"
        "- [ ] [P1] Deliver bounded implementation slice.\n"
        "  <!-- loopx:todo todo_id=todo_work_1 status=open task_class=advancement_task "
        "priority=P1 -->\n",
    )

    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "legacy-unmigrated-goal",
                        "domain": "diagnose-fixture",
                        "status": "active",
                        "repo": str(project),
                        "state_file": unmigrated_rel,
                        "adapter": {"kind": "fixture_connected_delivery_v0", "status": "connected-delivery"},
                        "quota": {"compute": 1.0, "window_hours": 24},
                    },
                    {
                        "id": "healthy-gate-goal",
                        "domain": "diagnose-fixture",
                        "status": "active",
                        "repo": str(project),
                        "state_file": gate_rel,
                        "adapter": {"kind": "fixture_connected_delivery_v0", "status": "connected-delivery"},
                        "quota": {"compute": 1.0, "window_hours": 24},
                    },
                    {
                        "id": "healthy-work-goal",
                        "domain": "diagnose-fixture",
                        "status": "active",
                        "repo": str(project),
                        "state_file": work_rel,
                        "adapter": {"kind": "fixture_connected_delivery_v0", "status": "connected-delivery"},
                        "quota": {"compute": 1.0, "window_hours": 24},
                    },
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    import_fixture_authority(registry, "healthy-gate-goal", provider=provider)
    import_fixture_authority(registry, "healthy-work-goal", provider=provider)
    capsys.readouterr()

    exit_code = main(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "diagnose",
            "--limit",
            "10",
        ]
    )
    assert exit_code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["selected_goal_id"] == "loopx-contract"

    selected = payload["selected"]
    assert selected["machine_signal"] == "status_health_attention"
    commands = selected["agent_commands"]
    assert len(commands) == 2
    assert all("loopx-contract" not in cmd for cmd in commands)
    assert all("quota should-run" not in cmd and "history" not in cmd for cmd in commands)

    by_goal = {row["goal_id"]: row for row in payload["goals"]}
    assert by_goal["loopx-contract"]["machine_signal"] == "status_health_attention"
    assert by_goal["legacy-unmigrated-goal"]["machine_signal"] == "status_health_attention"
    assert by_goal["healthy-gate-goal"]["machine_signal"] == "user_or_controller_attention"
    assert by_goal["healthy-work-goal"]["machine_signal"] == "agent_work_attention"

    for healthy_goal_id, expected_signal in (
        ("healthy-gate-goal", "user_or_controller_attention"),
        ("healthy-work-goal", "agent_work_attention"),
    ):
        assert (
            main(
                [
                    "--registry",
                    str(registry),
                    "--runtime-root",
                    str(runtime),
                    "--format",
                    "json",
                    "diagnose",
                    "--goal-id",
                    healthy_goal_id,
                ]
            )
            == 0
        )
        scoped_payload = json.loads(capsys.readouterr().out)
        assert scoped_payload["selected"]["machine_signal"] == expected_signal


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_diagnose_cli_preserves_contract_alert_when_registered_goal_shares_id(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    project = tmp_path / f"project-collision-{provider}"
    runtime = tmp_path / f"runtime-collision-{provider}"
    project.mkdir(parents=True)
    (project / "README.md").write_text("# Fixture\n", encoding="utf-8")

    unmigrated_rel = _write_goal_state(
        project,
        "legacy-unmigrated-goal",
        "---\nstatus: active\nupdated_at: 2026-01-01T00:00:00+00:00\n---\n\n"
        "# Legacy\n\n## Agent Todo\n\n- [ ] [P1] Pending legacy task.\n",
    )
    gate_rel = _write_goal_state(
        project,
        "healthy-gate-goal",
        "---\nstatus: active\nupdated_at: 2026-01-01T00:00:00+00:00\n---\n\n"
        "# Gate\n\n## User Todo\n\n"
        "- [ ] [P0] Confirm rollout gate.\n"
        "  <!-- loopx:todo todo_id=todo_gate_coll status=open task_class=user_gate "
        "action_kind=owner_decision priority=P0 -->\n",
    )
    colliding_rel = _write_goal_state(
        project,
        "loopx-contract",
        "---\nstatus: active\nupdated_at: 2026-01-01T00:00:00+00:00\n---\n\n"
        "# Work\n\n## Agent Todo\n\n"
        "- [ ] [P1] Deliver bounded implementation slice.\n"
        "  <!-- loopx:todo todo_id=todo_work_coll status=open task_class=advancement_task "
        "priority=P1 -->\n",
    )

    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "legacy-unmigrated-goal",
                        "domain": "diagnose-fixture",
                        "status": "active",
                        "repo": str(project),
                        "state_file": unmigrated_rel,
                        "adapter": {"kind": "fixture_connected_delivery_v0", "status": "connected-delivery"},
                        "quota": {"compute": 1.0, "window_hours": 24},
                    },
                    {
                        "id": "healthy-gate-goal",
                        "domain": "diagnose-fixture",
                        "status": "active",
                        "repo": str(project),
                        "state_file": gate_rel,
                        "adapter": {"kind": "fixture_connected_delivery_v0", "status": "connected-delivery"},
                        "quota": {"compute": 1.0, "window_hours": 24},
                    },
                    {
                        "id": "loopx-contract",
                        "domain": "diagnose-fixture",
                        "status": "active",
                        "repo": str(project),
                        "state_file": colliding_rel,
                        "adapter": {"kind": "fixture_connected_delivery_v0", "status": "connected-delivery"},
                        "quota": {"compute": 1.0, "window_hours": 24},
                    },
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    import_fixture_authority(registry, "healthy-gate-goal", provider=provider)
    import_fixture_authority(registry, "loopx-contract", provider=provider)
    capsys.readouterr()

    exit_code = main(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "diagnose",
            "--limit",
            "10",
        ]
    )
    assert exit_code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["selected_goal_id"] == "loopx-contract"

    selected = payload["selected"]
    assert selected["source"] == "contract"
    assert selected["status"] == "contract_check_failed"
    assert selected["machine_signal"] == "status_health_attention"
    assert selected["quota_signals"]["should_run"] is False
    assert selected["quota_signals"]["state"] == "blocked_health"
    selected_commands = selected["agent_commands"]
    assert len(selected_commands) == 2
    assert all("--goal-id" not in cmd for cmd in selected_commands)
    assert all("loopx-contract" not in cmd for cmd in selected_commands)

    goals = payload["goals"]
    assert goals[0]["goal_id"] == "loopx-contract"
    assert goals[0]["source"] == "contract"
    assert goals[0]["machine_signal"] == "status_health_attention"

    colliding_goals = [
        row for row in goals if row["goal_id"] == "loopx-contract" and row["source"] != "contract"
    ]
    assert len(colliding_goals) == 1
    real_goal_packet = colliding_goals[0]
    assert real_goal_packet["machine_signal"] == "agent_work_attention"
    assert len(real_goal_packet["agent_commands"]) == 4
    assert all("--goal-id loopx-contract" in cmd for cmd in real_goal_packet["agent_commands"])

    scoped_exit = main(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "diagnose",
            "--goal-id",
            "loopx-contract",
        ]
    )
    assert scoped_exit == 0
    scoped_payload = json.loads(capsys.readouterr().out)
    scoped_selected = scoped_payload["selected"]
    assert scoped_selected["goal_id"] == "loopx-contract"
    assert scoped_selected["source"] != "contract"
    assert scoped_selected["machine_signal"] == "agent_work_attention"
    assert len(scoped_selected["agent_commands"]) == 4
    assert all("--goal-id loopx-contract" in cmd for cmd in scoped_selected["agent_commands"])

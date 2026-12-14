"""Regression tests for ready-score scoped per-goal contract health handling."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.goals.contract_health import (
    CONTRACT_ERROR_DIAGNOSTIC_SCHEMA_VERSION,
    contract_error_diagnostic,
)
from loopx.control_plane.testing.canary_harness import (
    run_json_cli_result,
    write_fixture_registry,
)
from loopx.ready_score import (
    build_ready_score_report,
    render_ready_score_markdown,
    scoped_contract_failed_goal_ids,
    select_ready_score_goal_id,
)
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
)


def _check(payload: dict[str, Any], check_id: str) -> dict[str, Any]:
    assert payload["schema_version"] == "loopx_ready_score_report_v0"
    return next(check for check in payload["checks"] if check["id"] == check_id)


def _multi_goal_status(
    *,
    diagnostics: list[dict[str, Any]],
    errors: list[str] | None = None,
    global_errors: list[str] | None = None,
    history_goals: list[dict[str, Any]] | None = None,
    attention_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    error_messages = (
        list(errors)
        if errors is not None
        else [str(row.get("message") or "") for row in diagnostics if row.get("message")]
    )
    return {
        "ok": False,
        "contract": {
            "ok": False,
            "errors": error_messages,
            "global_errors": list(global_errors or []),
            "error_diagnostics": diagnostics,
        },
        "run_history": {
            "goals": history_goals
            if history_goals is not None
            else [
                {"id": "alpha-broken", "registry_member": True},
                {"id": "beta-healthy", "registry_member": True},
            ]
        },
        "attention_queue": {
            "items": attention_items
            if attention_items is not None
            else [
                {
                    "goal_id": "loopx-contract",
                    "status": "contract_check_failed",
                    "project_asset": {"owner": "codex"},
                },
                {
                    "goal_id": "alpha-broken",
                    "status": "canonical_authority_required",
                    "activation_state": "active",
                    "project_asset": {"owner": "codex"},
                },
                {
                    "goal_id": "beta-healthy",
                    "status": "active_state_agent_todo",
                    "activation_state": "active",
                    "project_asset": {"owner": "codex"},
                },
            ]
        },
    }


def test_select_goal_skips_scoped_contract_failed_goals_and_unregistered_entries() -> None:
    diag = contract_error_diagnostic(
        code="canonical_authority_required",
        message="alpha-broken: canonical authority required",
        goal_id="alpha-broken",
    )
    status = _multi_goal_status(
        diagnostics=[diag],
        history_goals=[
            {"id": "alpha-broken", "registry_member": True},
            {"id": "legacy-unregistered", "registry_member": False},
            {"id": "stopped-healthy", "registry_member": True},
            {"id": "beta-healthy", "registry_member": True},
        ],
        attention_items=[
            {
                "goal_id": "alpha-broken",
                "activation_state": "active",
                "project_asset": {"owner": "codex"},
            },
            {
                "goal_id": "legacy-unregistered",
                "activation_state": "active",
                "project_asset": {"owner": "codex"},
            },
            {
                "goal_id": "stopped-healthy",
                "activation_state": "stopped",
                "project_asset": {"owner": "codex"},
            },
            {
                "goal_id": "beta-healthy",
                "activation_state": "active",
                "project_asset": {"owner": "codex"},
            },
        ],
    )

    assert scoped_contract_failed_goal_ids(status) == {"alpha-broken"}
    assert select_ready_score_goal_id(status) == "beta-healthy"
    assert select_ready_score_goal_id(status, "alpha-broken") == "alpha-broken"


def test_select_goal_handles_multi_goal_scope_diagnostics_and_all_failed_fallback() -> None:
    diag = contract_error_diagnostic(
        code="canonical_authority_required",
        message="shared failure across alpha and beta",
        goal_ids=["alpha-broken", "beta-broken"],
    )
    status = _multi_goal_status(
        diagnostics=[diag],
        history_goals=[
            {"id": "alpha-broken", "registry_member": True},
            {"id": "beta-broken", "registry_member": True},
            {"id": "gamma-healthy", "registry_member": True},
        ],
        attention_items=[
            {"goal_id": "alpha-broken", "project_asset": {"owner": "codex"}},
            {"goal_id": "beta-broken", "project_asset": {"owner": "codex"}},
        ],
    )
    assert scoped_contract_failed_goal_ids(status) == {"alpha-broken", "beta-broken"}
    assert select_ready_score_goal_id(status) == "gamma-healthy"

    all_failed = _multi_goal_status(
        diagnostics=[diag],
        history_goals=[
            {"id": "alpha-broken", "registry_member": True},
            {"id": "beta-broken", "registry_member": True},
        ],
        attention_items=[
            {"goal_id": "alpha-broken", "project_asset": {"owner": "codex"}},
            {"goal_id": "beta-broken", "project_asset": {"owner": "codex"}},
        ],
    )
    assert select_ready_score_goal_id(all_failed) == "alpha-broken"


def test_scoped_contract_failed_goal_ids_fails_closed_on_global_or_malformed_errors() -> None:
    goal_diag = contract_error_diagnostic(
        code="canonical_authority_required",
        message="alpha-broken failed",
        goal_id="alpha-broken",
    )
    global_diag = contract_error_diagnostic(
        code="registry_corrupt",
        message="global registry invalid",
    )
    assert scoped_contract_failed_goal_ids(
        _multi_goal_status(
            diagnostics=[goal_diag],
            global_errors=["global registry invalid"],
        )
    ) == set()
    assert scoped_contract_failed_goal_ids(
        _multi_goal_status(diagnostics=[goal_diag, global_diag])
    ) == set()
    assert scoped_contract_failed_goal_ids(
        _multi_goal_status(
            diagnostics=[
                {
                    **goal_diag,
                    "schema_version": f"{CONTRACT_ERROR_DIAGNOSTIC_SCHEMA_VERSION}_wrong",
                }
            ]
        )
    ) == set()
    assert scoped_contract_failed_goal_ids(
        _multi_goal_status(
            diagnostics=[goal_diag],
            errors=["alpha-broken failed", "unprojected extra error"],
        )
    ) == set()
    assert scoped_contract_failed_goal_ids(
        _multi_goal_status(
            diagnostics=[
                contract_error_diagnostic(
                    code="canonical_authority_required",
                    message="ghost-goal failed",
                    goal_id="ghost-goal",
                )
            ]
        )
    ) == set()
    assert scoped_contract_failed_goal_ids(
        _multi_goal_status(
            diagnostics=[goal_diag],
            history_goals=[{"id": "alpha-broken", "registry_member": False}],
        )
    ) == set()


def test_registry_hygiene_discloses_unhealthy_registered_goal_count() -> None:
    doctor = {
        "ok": True,
        "skills": {"loopx-project": {"exists": True, "required_phrases": True}},
        "install_freshness": {"status": "fresh", "reason": "fresh"},
    }
    status = {
        "ok": True,
        "goal_filter": "beta-healthy",
        "run_count": 3,
        "contract": {"ok": True, "summary": {"errors": 0}},
        "attention_queue": {
            "items": [
                {
                    "goal_id": "beta-healthy",
                    "active_state_next_action": "continue work",
                    "agent_todos": {
                        "open_count": 1,
                        "first_executable_items": [{"todo_id": "todo_1"}],
                    },
                    "user_todos": {"open_count": 0},
                }
            ]
        },
        "global_registry": {"ok": True, "summary": {"high": 0, "action": 0}},
    }

    clean = build_ready_score_report(
        doctor_payload=doctor,
        status_payload=status,
        goal_id="beta-healthy",
    )
    clean_hygiene = _check(clean, "registry_hygiene")
    assert clean_hygiene["status"] == "pass"
    assert clean_hygiene["points"] == 6
    assert "unhealthy_goals=" not in clean_hygiene["detail"]

    degraded = build_ready_score_report(
        doctor_payload=doctor,
        status_payload=status,
        goal_id="beta-healthy",
        unhealthy_registered_goal_count=3,
    )
    hygiene = _check(degraded, "registry_hygiene")
    assert hygiene["status"] == "warn"
    assert hygiene["points"] == 4
    assert "unhealthy_goals=3" in hygiene["detail"]
    assert "loopx global-risks" in str(hygiene["action"])
    rendered = render_ready_score_markdown(degraded)
    assert "unhealthy_goals=3" in rendered
    assert "loopx global-risks" in rendered

    bad_registry = build_ready_score_report(
        doctor_payload=doctor,
        status_payload={
            **status,
            "global_registry": {"ok": False, "summary": {"high": 1, "action": 0}},
        },
        goal_id="beta-healthy",
        unhealthy_registered_goal_count=2,
    )
    bad_hygiene = _check(bad_registry, "registry_hygiene")
    assert bad_hygiene["status"] == "fail"
    assert bad_hygiene["points"] == 0
    assert "unhealthy_goals=2" in bad_hygiene["detail"]
    assert "resolve registry findings" in str(bad_hygiene["action"])


def _write_mixed_sqlite_registry(tmp_path: Path) -> tuple[Path, Path]:
    project_bad = tmp_path / "project-bad"
    project_bad.mkdir()
    state_bad = project_bad / "state.md"
    state_bad.write_text(
        "---\nstatus: active\nwaiting_on: codex\n---\n# Bad\n\n## Agent Todo\n",
        encoding="utf-8",
    )

    project_good = tmp_path / "project-good"
    project_good.mkdir()
    state_good = project_good / "state.md"
    state_good.write_text(
        "---\nstatus: active\nwaiting_on: codex\n---\n# Good\n\n## Agent Todo\n- [ ] [P1] ship fix\n\n## Next Action\n- [P1] ship fix\n",
        encoding="utf-8",
    )

    registry = tmp_path / "registry.json"
    runtime = tmp_path / "runtime"
    tmp_good_registry = tmp_path / "good-only.json"
    write_fixture_registry(
        project=project_bad,
        runtime_root=runtime,
        registry_path=registry,
        goal_id="alpha-unmigrated",
        domain="engineering",
        adapter_kind="generic_project_goal_v0",
        state_file=str(state_bad),
        registered_agents=["worker"],
    )
    write_fixture_registry(
        project=project_good,
        runtime_root=runtime,
        registry_path=tmp_good_registry,
        goal_id="beta-healthy",
        domain="engineering",
        adapter_kind="generic_project_goal_v0",
        state_file=str(state_good),
        registered_agents=["worker"],
    )
    merged = json.loads(registry.read_text(encoding="utf-8"))
    good_doc = json.loads(tmp_good_registry.read_text(encoding="utf-8"))
    merged["goals"].extend(good_doc["goals"])
    registry.write_text(json.dumps(merged, indent=2), encoding="utf-8")

    projection = build_todo_runtime_shadow_projection(
        goal_id="beta-healthy",
        todos=[],
        handoff_mode="soft_claim",
    )
    initialize_canonical_authority(
        runtime,
        "beta-healthy",
        projection,
        state_path=state_good,
        provider="sqlite",
    )
    add_code, add_payload = run_json_cli_result(
        "todo",
        "add",
        "--goal-id",
        "beta-healthy",
        "--role",
        "agent",
        "--priority",
        "P1",
        "--text",
        "ship fix",
        registry_path=registry,
        runtime_root=runtime,
    )
    assert add_code == 0, add_payload
    return registry, runtime


def test_cli_ready_score_selects_healthy_goal_and_discloses_unhealthy_sibling(
    tmp_path: Path,
) -> None:
    registry, runtime = _write_mixed_sqlite_registry(tmp_path)

    code, payload = run_json_cli_result(
        "ready-score",
        registry_path=registry,
        runtime_root=runtime,
    )
    assert code == 0, payload
    assert payload["goal_id"] == "beta-healthy"
    assert "alpha-unmigrated" not in json.dumps(payload)
    assert _check(payload, "status_contract")["status"] == "pass"
    assert _check(payload, "goal_connection")["status"] == "pass"
    hygiene = _check(payload, "registry_hygiene")
    assert hygiene["status"] == "warn"
    assert "unhealthy_goals=1" in hygiene["detail"]

    bad_code, bad_payload = run_json_cli_result(
        "ready-score",
        "--goal-id",
        "alpha-unmigrated",
        registry_path=registry,
        runtime_root=runtime,
    )
    assert bad_code == 0, bad_payload
    assert bad_payload["goal_id"] == "alpha-unmigrated"
    assert bad_payload["grade"] == "not_ready"
    bad_status = _check(bad_payload, "status_contract")
    assert bad_status["status"] == "fail"
    assert "Canonical authority" in bad_status["detail"]

    explicit_good_code, explicit_good_payload = run_json_cli_result(
        "ready-score",
        "--goal-id",
        "beta-healthy",
        registry_path=registry,
        runtime_root=runtime,
    )
    assert explicit_good_code == 0, explicit_good_payload
    assert explicit_good_payload["goal_id"] == "beta-healthy"
    assert "unhealthy_goals=" not in _check(explicit_good_payload, "registry_hygiene")["detail"]

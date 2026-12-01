"""ready-score scores readiness gaps that status and quota report, instead of aborting on them."""
from __future__ import annotations

from pathlib import Path

import pytest

from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.testing.canary_harness import run_json_cli_result, write_fixture_registry
from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority


def _goal(tmp_path: Path, *, canonical: bool, registered_agents: tuple[str, ...]) -> tuple[Path, Path]:
    project = tmp_path / "project"
    project.mkdir()
    state = project / "state.md"
    state.write_text("---\nstatus: active\nwaiting_on: codex\n---\n# Example\n\n## Agent Todo\n", encoding="utf-8")
    registry, runtime = tmp_path / "registry.json", tmp_path / "runtime"
    write_fixture_registry(project=project, runtime_root=runtime, registry_path=registry,
                           goal_id="selected", domain="engineering", adapter_kind="generic_project_goal_v0",
                           state_file=str(state), registered_agents=list(registered_agents))
    if canonical:
        projection = build_todo_runtime_shadow_projection(goal_id="selected", todos=[], handoff_mode="soft_claim")
        initialize_canonical_authority(runtime, "selected", projection, state_path=state, provider="sqlite")
    return registry, runtime


def _check(payload: dict, check_id: str) -> dict:
    assert payload["schema_version"] == "loopx_ready_score_report_v0"
    return next(check for check in payload["checks"] if check["id"] == check_id)


@pytest.mark.parametrize("registered_agents", [(), ("worker",)])
def test_unusable_agent_id_is_scored_as_a_quota_gap(tmp_path: Path, registered_agents: tuple[str, ...]) -> None:
    registry, runtime = _goal(tmp_path, canonical=True, registered_agents=registered_agents)
    # No roster, or an agent id outside it: quota should-run rejects the identity.
    _code, payload = run_json_cli_result("ready-score", "--goal-id", "selected", "--agent-id", "stranger",
                                         registry_path=registry, runtime_root=runtime)
    quota = _check(payload, "quota_scheduler")
    assert quota["status"] == "fail" and quota["points"] == 0
    assert "quota_state=blocked_health" in quota["detail"] and "reason=" in quota["detail"]


@pytest.mark.parametrize("goal_args", [("--goal-id", "selected"), ()])
def test_goal_without_canonical_authority_is_scored_not_raised(
    tmp_path: Path, goal_args: tuple[str, ...],
) -> None:
    registry, runtime = _goal(tmp_path, canonical=False, registered_agents=("worker",))
    _code, payload = run_json_cli_result("ready-score", *goal_args,
                                         registry_path=registry, runtime_root=runtime)
    assert payload["goal_id"] == "selected"
    assert payload["grade"] == "not_ready"
    status_check = _check(payload, "status_contract")
    assert status_check["status"] == "fail" and "Canonical authority" in status_check["detail"]

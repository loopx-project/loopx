"""agent-directory reports an unmigrated Goal instead of crashing with a traceback."""
from __future__ import annotations

from pathlib import Path

from loopx.control_plane.testing.canary_harness import run_json_cli_result, write_fixture_registry


def test_agent_directory_reports_a_goal_without_canonical_authority(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    state = project / "state.md"
    state.write_text("---\nstatus: active\nwaiting_on: codex\n---\n# Example\n\n## Agent Todo\n", encoding="utf-8")
    registry, runtime = tmp_path / "registry.json", tmp_path / "runtime"
    write_fixture_registry(
        project=project,
        runtime_root=runtime,
        registry_path=registry,
        goal_id="selected",
        domain="engineering",
        adapter_kind="generic_project_goal_v0",
        state_file=str(state),
        registered_agents=["worker"],
    )
    code, payload = run_json_cli_result(
        "agent-directory", "--goal-id", "selected",
        registry_path=registry, runtime_root=runtime,
    )
    assert code == 1 and payload["ok"] is False
    assert payload["error_code"] == "agent_directory_collection_failed"
    assert "Canonical authority" in payload["reason"]

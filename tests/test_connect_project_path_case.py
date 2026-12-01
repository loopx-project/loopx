from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.cli import main
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_source_fixture,
    isolate_sqlite_runtime,
)


def _run_connect(capsys, *args: str) -> tuple[int, dict[str, object]]:
    code = main(["--format", "json", *args])
    return code, json.loads(capsys.readouterr().out)


def _connect(project: Path | None, capsys, *, goal_id: str = "case-goal") -> dict[str, object]:
    args = ["connect", "--goal-id", goal_id, "--no-global-sync"]
    if project is not None:
        args += ["--project", str(project)]
    code, payload = _run_connect(capsys, *args)
    assert code == 0, payload
    return payload


def _case_variant(tmp_path: Path) -> tuple[Path, Path]:
    project = (tmp_path / "Project").resolve()
    project.mkdir()
    typed = project.with_name("pROJECT")
    if not typed.exists():
        pytest.skip("needs a case-insensitive filesystem")
    return project, typed


def _registered_repos(project: Path) -> set[str]:
    registry = json.loads((project / ".loopx" / "registry.json").read_text(encoding="utf-8"))
    return {goal["repo"] for goal in registry["goals"]}


def test_a_goal_connected_with_another_spelling_reconnects_from_the_project(
    tmp_path, monkeypatch, capsys
):
    project, typed = _case_variant(tmp_path)
    monkeypatch.chdir(tmp_path)
    _connect(typed, capsys)
    assert _registered_repos(project) == {str(typed)}

    # The canonical creation binding records the registered spelling, so every
    # later connect of the same directory keeps it.
    monkeypatch.chdir(project)
    assert _connect(None, capsys)["registry_goal_action"] == "kept-existing"
    monkeypatch.chdir(tmp_path)
    assert _connect(typed, capsys)["registry_goal_action"] == "kept-existing"
    assert _registered_repos(project) == {str(typed)}


def test_a_goal_reconnects_with_a_differently_cased_project_path(tmp_path, monkeypatch, capsys):
    project, typed = _case_variant(tmp_path)
    monkeypatch.chdir(project)
    _connect(None, capsys)
    assert _registered_repos(project) == {str(project)}

    monkeypatch.chdir(tmp_path)
    assert _connect(typed, capsys)["registry_goal_action"] == "kept-existing"
    assert _registered_repos(project) == {str(project)}


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_a_promoted_goal_registered_through_a_symlink_reconnects_from_the_physical_project(
    tmp_path, monkeypatch, capsys, provider
):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    physical = (tmp_path / "physical-project").resolve()
    physical.mkdir()
    linked = tmp_path / "linked-project"
    try:
        linked.symlink_to(physical, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are unavailable in this environment")

    goal_id, runtime = "migrated-goal", tmp_path / "runtime"
    state_rel = f".loopx/goals/{goal_id}/ACTIVE_GOAL_STATE.md"
    state = physical / state_rel
    state.parent.mkdir(parents=True)
    state.write_text(
        f"---\ngoal_id: {goal_id}\nhandoff_mode: soft_claim\n---\n\n"
        "## Agent Todo\n\n- [ ] Keep migrated work\n"
        "  <!-- loopx:todo todo_id=todo_keep role=agent task_class=advancement_task -->\n",
        encoding="utf-8",
    )
    registry = physical / ".loopx" / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": goal_id,
                        "repo": str(linked),
                        "state_file": state_rel,
                        "coordination": {"registered_agents": ["agent-a"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    initialized = initialize_canonical_source_fixture(
        runtime, goal_id, state_path=state, provider=provider
    )
    before_state = state.read_bytes()

    monkeypatch.chdir(physical)
    reconnected = _connect(None, capsys, goal_id=goal_id)
    assert (reconnected["registry_goal_action"], reconnected["state_action"]) == (
        "kept-existing",
        "kept-existing",
    )
    assert reconnected["storage_selection"] is None
    assert reconnected["authority_read"] == {
        "provider_revision": initialized["provider_revision"],
        "cursor": initialized["cursor"],
        "source_authority": f"{provider}_v0",
        "decision_read_from_provider": True,
        "legacy_fallback_used": False,
    }

    monkeypatch.chdir(tmp_path)
    via_link = _connect(linked, capsys, goal_id=goal_id)
    assert via_link["registry_goal_action"] == "kept-existing"
    assert via_link["authority_read"] == reconnected["authority_read"]

    # Redirected state routes and other directories remain rejected.
    other_state, other_project = tmp_path / "other-state.md", (tmp_path / "other-project").resolve()
    other_project.mkdir()
    for args in (
        ("connect", "--project", str(physical), "--goal-id", goal_id, "--state-file", str(other_state), "--no-global-sync"),
        ("--registry", str(registry), "connect", "--project", str(other_project), "--goal-id", goal_id, "--no-global-sync"),
    ):
        code, refused = _run_connect(capsys, *args)
        assert code != 0 and refused["ok"] is False
        assert "Canonical reconnect must use its registered project and state route" in str(
            refused["error"]
        )
    assert not other_state.exists()
    assert _registered_repos(physical) == {str(linked)}
    assert state.read_bytes() == before_state

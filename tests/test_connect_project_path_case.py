from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.cli import main


def _connect(project: Path | None, capsys) -> dict[str, object]:
    argv = ["--format", "json", "connect", "--goal-id", "case-goal", "--no-global-sync"]
    if project is not None:
        argv += ["--project", str(project)]
    code = main(argv)
    payload = json.loads(capsys.readouterr().out)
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

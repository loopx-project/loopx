"""Regression tests for shared-goal-alignment runtime-root anchoring and CLI validation."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from canonical_authority_fixture import initialize_canonical_source_fixture
from loopx.cli_commands.shared_goal_alignment import project_shared_goal_alignment
from tests.control_plane.test_shared_goal_alignment import (
    GOAL_ID,
    _default_todo_specs,
    _todo_lines,
)


def _run_cli_subprocess(
    argv: list[str], *, cwd: Path
) -> tuple[int, dict[str, Any], str]:
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *argv],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    assert "Traceback" not in proc.stderr, proc.stderr
    assert "Traceback" not in proc.stdout, proc.stdout
    payload = json.loads(proc.stdout)
    return proc.returncode, payload, proc.stderr


def _write_relative_runtime_fixture(
    root: Path, *, runtime_rel: str = ".loopx-runtime"
) -> dict[str, Path]:
    project = root / "project"
    runtime = project / runtime_rel
    state_relative = Path(".codex") / "goals" / GOAL_ID / "ACTIVE_GOAL_STATE.md"
    state_file = project / state_relative
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        "---\nstatus: active\nupdated_at: 2026-09-01T00:00:00Z\n---\n\n"
        "# Active Goal State\n\n## Agent Todo\n\n"
        + "\n".join(_todo_lines(_default_todo_specs()))
        + "\n",
        encoding="utf-8",
    )

    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": runtime_rel,
                "goals": [
                    {
                        "id": GOAL_ID,
                        "domain": "shared-goal-alignment-stage1",
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state_relative),
                        "coordination": {
                            "agent_model": "peer_v1",
                            "registered_agents": ["agent-a", "agent-b"],
                        },
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    initialize_canonical_source_fixture(
        runtime, GOAL_ID, state_path=state_file, provider="sqlite"
    )
    return {
        "project": project,
        "runtime": runtime,
        "registry": registry,
        "state_file": state_file,
    }


@pytest.mark.parametrize("command", ["shared-goal-alignment", "goal-alignment"])
def test_foreign_cwd_relative_common_runtime_root_projects_alignment(
    tmp_path: Path, command: str
) -> None:
    paths = _write_relative_runtime_fixture(tmp_path)
    foreign = tmp_path / "foreign-cwd"
    foreign.mkdir()

    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            command,
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            "agent-a",
        ],
        cwd=foreign,
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert payload["schema_version"] == "shared_goal_alignment_v0"
    assert payload["goal_id"] == GOAL_ID
    assert payload["agent_id"] == "agent-a"
    assert payload["frontier_counts"]["current_agent_claimed_advancement_count"] == 1
    assert not (foreign / ".loopx-runtime").exists()


def test_foreign_cwd_relative_cli_runtime_root_override_anchors_to_project(
    tmp_path: Path,
) -> None:
    paths = _write_relative_runtime_fixture(tmp_path, runtime_rel=".custom-runtime")
    registry_data = json.loads(paths["registry"].read_text(encoding="utf-8"))
    registry_data.pop("common_runtime_root")
    paths["registry"].write_text(json.dumps(registry_data), encoding="utf-8")

    foreign = tmp_path / "foreign-override"
    foreign.mkdir()

    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "--runtime-root",
            ".custom-runtime",
            "shared-goal-alignment",
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            "agent-a",
        ],
        cwd=foreign,
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert payload["schema_version"] == "shared_goal_alignment_v0"
    assert not (foreign / ".custom-runtime").exists()


def test_python_api_anchors_relative_runtime_root_in_foreign_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _write_relative_runtime_fixture(tmp_path)
    foreign = tmp_path / "foreign-api"
    foreign.mkdir()
    monkeypatch.chdir(foreign)

    projection = project_shared_goal_alignment(
        goal_id=GOAL_ID,
        agent_id="agent-a",
        project=paths["project"],
        registry_path=paths["registry"],
        runtime_root=Path(".loopx-runtime"),
    )
    assert projection["schema_version"] == "shared_goal_alignment_v0"
    assert projection["goal_id"] == GOAL_ID
    assert not (foreign / ".loopx-runtime").exists()


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--runtime-root", ""),
        ("--runtime-root", "   "),
        ("--project", ""),
        ("--project", "   "),
        ("--goal-id", ""),
        ("--goal-id", "   "),
        ("--agent-id", ""),
        ("--agent-id", "   "),
    ],
)
def test_blank_cli_flags_fail_closed_even_with_valid_registry(
    tmp_path: Path, flag: str, value: str
) -> None:
    paths = _write_relative_runtime_fixture(tmp_path)
    # Use absolute common_runtime_root so empty --runtime-root / --project would
    # otherwise silently fall back and succeed with rc=0.
    registry_data = json.loads(paths["registry"].read_text(encoding="utf-8"))
    registry_data["common_runtime_root"] = str(paths["runtime"])
    paths["registry"].write_text(json.dumps(registry_data), encoding="utf-8")

    argv = ["--format", "json", "--registry", str(paths["registry"])]
    if flag == "--runtime-root":
        argv += [
            "--runtime-root",
            value,
            "shared-goal-alignment",
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            "agent-a",
        ]
    elif flag == "--project":
        argv += [
            "shared-goal-alignment",
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            "agent-a",
            "--project",
            value,
        ]
    elif flag == "--goal-id":
        argv += [
            "shared-goal-alignment",
            "--goal-id",
            value,
            "--agent-id",
            "agent-a",
        ]
    else:
        argv += [
            "shared-goal-alignment",
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            value,
        ]

    rc, payload, _ = _run_cli_subprocess(argv, cwd=paths["project"])
    assert rc == 1
    assert payload["ok"] is False
    assert flag in payload["error"]
    assert "empty or whitespace-only" in payload["error"]


@pytest.mark.parametrize("goal_id", ["..", "../victim", "/victim", "a/b"])
def test_path_traversal_goal_id_fails_closed(tmp_path: Path, goal_id: str) -> None:
    paths = _write_relative_runtime_fixture(tmp_path)
    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "shared-goal-alignment",
            "--goal-id",
            goal_id,
            "--agent-id",
            "agent-a",
        ],
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "single path segment" in payload["error"]


@pytest.mark.parametrize("bad_common_runtime_root", ["", "   ", 12345, ["bad"]])
def test_invalid_common_runtime_root_fails_closed(
    tmp_path: Path, bad_common_runtime_root: Any
) -> None:
    paths = _write_relative_runtime_fixture(tmp_path)
    registry_data = json.loads(paths["registry"].read_text(encoding="utf-8"))
    registry_data["common_runtime_root"] = bad_common_runtime_root
    paths["registry"].write_text(json.dumps(registry_data), encoding="utf-8")

    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "shared-goal-alignment",
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            "agent-a",
        ],
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "common_runtime_root must be a non-empty string" in payload["error"]


@pytest.mark.parametrize("kind", ["malformed", "directory"])
def test_unreadable_registry_returns_structured_error(
    tmp_path: Path, kind: str
) -> None:
    bad_registry = tmp_path / ("bad-dir" if kind == "directory" else "bad.json")
    if kind == "directory":
        bad_registry.mkdir()
    else:
        bad_registry.write_text("{not valid json", encoding="utf-8")

    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(bad_registry),
            "shared-goal-alignment",
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            "agent-a",
            "--project",
            str(tmp_path),
        ],
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "goal registry is unreadable" in payload["error"]

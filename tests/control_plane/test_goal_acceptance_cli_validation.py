"""Regression tests for goal-acceptance CLI validation, path expansion, and runtime-root anchoring."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from canonical_authority_fixture import initialize_canonical_source_fixture


def _run_cli_subprocess(
    argv: list[str], *, cwd: Path, env: dict[str, str] | None = None
) -> tuple[int, dict[str, Any], str]:
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *argv],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "Traceback" not in proc.stderr, proc.stderr
    assert "Traceback" not in proc.stdout, proc.stdout
    payload = json.loads(proc.stdout)
    return proc.returncode, payload, proc.stderr


def _write_promoted_goal_fixture(
    tmp_path: Path, *, runtime_rel: str = ".loopx-runtime", relative_runtime: bool = False
) -> dict[str, Path]:
    project = tmp_path / "project"
    runtime = project / runtime_rel
    state_rel = Path(".loopx") / "goals" / "acc-goal" / "ACTIVE_GOAL_STATE.md"
    state_file = project / state_rel
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        "---\nstatus: active\nupdated_at: 2026-09-01T00:00:00Z\n---\n\n# Active Goal State\n\n## Agent Todo\n",
        encoding="utf-8",
    )
    registry = project / ".loopx" / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": runtime_rel if relative_runtime else str(runtime),
                "goals": [
                    {
                        "id": "acc-goal",
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state_rel),
                        "coordination": {"registered_agents": ["agent-a"]},
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    initialize_canonical_source_fixture(
        runtime, "acc-goal", state_path=state_file, provider="sqlite"
    )
    return {"project": project, "runtime": runtime, "registry": registry}


def test_foreign_cwd_relative_runtime_root_anchors_to_project(tmp_path: Path) -> None:
    paths = _write_promoted_goal_fixture(tmp_path, runtime_rel=".custom-rt")
    foreign = tmp_path / "foreign"
    foreign.mkdir()

    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "--runtime-root",
            ".custom-rt",
            "goal-acceptance",
            "inspect",
            "--goal-id",
            "acc-goal",
        ],
        cwd=foreign,
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert not (foreign / ".custom-rt").exists()


@pytest.mark.parametrize(
    ("flag", "value", "extra"),
    [
        ("--runtime-root", "", ["goal-acceptance", "inspect", "--goal-id", "acc-goal"]),
        ("--runtime-root", "   ", ["goal-acceptance", "inspect", "--goal-id", "acc-goal"]),
        ("--goal-id", "", ["goal-acceptance", "inspect"]),
        ("--goal-id", "   ", ["goal-acceptance", "inspect"]),
        ("--agent-id", "", ["goal-acceptance", "inspect", "--goal-id", "acc-goal"]),
        ("--agent-id", "   ", ["goal-acceptance", "inspect", "--goal-id", "acc-goal"]),
        ("--proposal-id", "", ["goal-acceptance", "inspect-proposal", "--goal-id", "acc-goal"]),
        ("--proposal-id", "   ", ["goal-acceptance", "inspect-proposal", "--goal-id", "acc-goal"]),
        ("--operation-id", "", ["goal-acceptance", "prepare", "--goal-id", "acc-goal", "--document", "doc.json"]),
        ("--operation-id", "   ", ["goal-acceptance", "prepare", "--goal-id", "acc-goal", "--document", "doc.json"]),
        ("--expected-provider-revision", "", ["goal-acceptance", "clear-checks", "--goal-id", "acc-goal"]),
        ("--expected-provider-revision", "   ", ["goal-acceptance", "clear-checks", "--goal-id", "acc-goal"]),
        ("--document", "", ["goal-acceptance", "prepare", "--goal-id", "acc-goal", "--operation-id", "op1"]),
        ("--document", "   ", ["goal-acceptance", "prepare", "--goal-id", "acc-goal", "--operation-id", "op1"]),
        ("--candidate-ref", "", ["goal-acceptance", "run-tree", "--goal-id", "acc-goal", "--expected-provider-revision", "rev1", "--operation-id", "op1"]),
        ("--candidate-ref", "   ", ["goal-acceptance", "run-tree", "--goal-id", "acc-goal", "--expected-provider-revision", "rev1", "--operation-id", "op1"]),
        ("--baseline-cwd", "", ["goal-acceptance", "run-tree", "--goal-id", "acc-goal", "--expected-provider-revision", "rev1", "--operation-id", "op1"]),
        ("--baseline-cwd", "   ", ["goal-acceptance", "run-tree", "--goal-id", "acc-goal", "--expected-provider-revision", "rev1", "--operation-id", "op1"]),
        ("--suite", "", ["goal-acceptance", "run-tree", "--goal-id", "acc-goal", "--expected-provider-revision", "rev1", "--operation-id", "op1"]),
        ("--suite", "   ", ["goal-acceptance", "run-tree", "--goal-id", "acc-goal", "--expected-provider-revision", "rev1", "--operation-id", "op1"]),
        ("--pack-id", "", ["goal-acceptance", "run-tree", "--goal-id", "acc-goal", "--expected-provider-revision", "rev1", "--operation-id", "op1"]),
        ("--pack-id", "   ", ["goal-acceptance", "run-tree", "--goal-id", "acc-goal", "--expected-provider-revision", "rev1", "--operation-id", "op1"]),
    ],
)
def test_blank_cli_flags_fail_closed(
    tmp_path: Path, flag: str, value: str, extra: list[str]
) -> None:
    paths = _write_promoted_goal_fixture(tmp_path)
    if flag == "--runtime-root":
        argv = ["--format", "json", "--registry", str(paths["registry"]), flag, value, *extra]
    else:
        argv = ["--format", "json", "--registry", str(paths["registry"]), *extra, flag, value]

    rc, payload, _ = _run_cli_subprocess(argv, cwd=paths["project"])
    assert rc == 1
    assert payload["ok"] is False
    assert flag in payload["error"]
    assert "empty or whitespace-only" in payload["error"]


@pytest.mark.parametrize("goal_id", ["..", "../victim", "/victim", "a/b"])
def test_path_traversal_goal_id_fails_closed(tmp_path: Path, goal_id: str) -> None:
    paths = _write_promoted_goal_fixture(tmp_path)
    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "goal-acceptance",
            "inspect",
            "--goal-id",
            goal_id,
        ],
        cwd=paths["project"],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "single path segment" in payload["error"]


@pytest.mark.parametrize(
    "extra",
    [
        ["--candidate-ref", "HEAD"],
        ["--baseline-cwd", "."],
        ["--run-mounted-packs"],
        ["--pack-id", "pack-a"],
        ["--suite", "core.py"],
    ],
)
def test_run_tree_flags_rejected_on_non_run_tree_actions(
    tmp_path: Path, extra: list[str]
) -> None:
    paths = _write_promoted_goal_fixture(tmp_path)
    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "goal-acceptance",
            "inspect",
            "--goal-id",
            "acc-goal",
            *extra,
        ],
        cwd=paths["project"],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "require action run-tree" in payload["error"]


def test_invalid_path_targets_and_tilde_expansion(tmp_path: Path) -> None:
    paths = _write_promoted_goal_fixture(tmp_path)
    regular_file = tmp_path / "not-a-dir.txt"
    regular_file.write_text("x", encoding="utf-8")
    broken_link = tmp_path / "broken-link"
    broken_link.symlink_to(tmp_path / "missing-target")

    # 1) Regular file and broken symlink --runtime-root fail closed.
    for target, expected in [
        (regular_file, "must be a directory"),
        (broken_link, "broken symlink"),
    ]:
        rc, payload, _ = _run_cli_subprocess(
            [
                "--format",
                "json",
                "--registry",
                str(paths["registry"]),
                "--runtime-root",
                str(target),
                "goal-acceptance",
                "inspect",
                "--goal-id",
                "acc-goal",
            ],
            cwd=paths["project"],
        )
        assert rc == 1
        assert payload["ok"] is False
        assert expected in payload["error"]

    # 2) Directory and broken symlink --document fail closed cleanly.
    for doc_target, expected in [
        (tmp_path, "not a directory"),
        (broken_link, "broken symlink"),
    ]:
        rc, payload, _ = _run_cli_subprocess(
            [
                "--format",
                "json",
                "--registry",
                str(paths["registry"]),
                "goal-acceptance",
                "prepare",
                "--goal-id",
                "acc-goal",
                "--operation-id",
                "op1",
                "--document",
                str(doc_target),
            ],
            cwd=paths["project"],
        )
        assert rc == 1
        assert payload["ok"] is False
        assert expected in payload["error"]

    # 3) Regular file and broken symlink --baseline-cwd fail closed on run-tree.
    for cwd_target, expected in [
        (regular_file, "must be a directory"),
        (broken_link, "broken symlink"),
    ]:
        rc, payload, _ = _run_cli_subprocess(
            [
                "--format",
                "json",
                "--registry",
                str(paths["registry"]),
                "goal-acceptance",
                "run-tree",
                "--goal-id",
                "acc-goal",
                "--expected-provider-revision",
                "rev1",
                "--operation-id",
                "op1",
                "--baseline-cwd",
                str(cwd_target),
            ],
            cwd=paths["project"],
        )
        assert rc == 1
        assert payload["ok"] is False
        assert expected in payload["error"]

    # 4) Unknown ~user paths fail closed cleanly with expansion error.
    for argv in [
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "--runtime-root",
            "~loopx-missing-account/rt",
            "goal-acceptance",
            "inspect",
            "--goal-id",
            "acc-goal",
        ],
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "goal-acceptance",
            "prepare",
            "--goal-id",
            "acc-goal",
            "--operation-id",
            "op1",
            "--document",
            "~loopx-missing-account/doc.json",
        ],
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "goal-acceptance",
            "run-tree",
            "--goal-id",
            "acc-goal",
            "--expected-provider-revision",
            "rev1",
            "--operation-id",
            "op1",
            "--baseline-cwd",
            "~loopx-missing-account/base",
        ],
    ]:
        rc, payload, _ = _run_cli_subprocess(argv, cwd=paths["project"])
        assert rc == 1
        assert payload["ok"] is False
        assert "home directory expansion failed" in payload["error"]

    # 5) Valid ~/doc.json expands HOME cleanly (reaches JSON validation, not ENOENT).
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    (fake_home / "doc.json").write_text("[1, 2, 3]", encoding="utf-8")
    env = {**os.environ, "HOME": str(fake_home)}
    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "goal-acceptance",
            "prepare",
            "--goal-id",
            "acc-goal",
            "--operation-id",
            "op1",
            "--document",
            "~/doc.json",
        ],
        cwd=paths["project"],
        env=env,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "must be a JSON object" in payload["error"]

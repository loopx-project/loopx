"""Real CLI validation regressions for `loopx task-lease`."""
from __future__ import annotations

from collections.abc import Iterator
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)
from loopx.control_plane.coordination.authority_source_capture import (
    build_todo_runtime_shadow_projection,
)

GOAL = "lease-cli-validation"
TODO = "todo_lease_cli_validation"


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="task-lease-cli-val-"):
        yield


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "Traceback (most recent call last):" not in proc.stderr, proc.stderr
    assert "Traceback (most recent call last):" not in proc.stdout, proc.stdout
    payload = json.loads(proc.stdout)
    return proc.returncode, payload, proc.stderr


def _seed_goal(
    base: Path,
    *,
    runtime_name: str = "runtime",
    common_runtime_root: Any = ...,
) -> tuple[Path, Path, Path, Path]:
    project = base / "project"
    project.mkdir(parents=True, exist_ok=True)
    runtime = project / runtime_name
    state = project / "state.md"
    state.write_text(
        "# Validation\n\n## Agent Todo\n\n- [ ] Validate lease CLI.\n"
        f"  <!-- loopx:todo todo_id={TODO} status=open task_class=advancement_task claimed_by=peer-a required_write_scopes=src/** -->\n",
        encoding="utf-8",
    )
    registry_dir = project / ".loopx"
    registry_dir.mkdir(parents=True, exist_ok=True)
    registry = registry_dir / "registry.json"
    reg_payload: dict[str, Any] = {
        "goals": [
            {
                "id": GOAL,
                "repo": str(project),
                "state_file": state.name,
                "coordination": {"registered_agents": ["peer-a", "peer-b"]},
            }
        ],
    }
    if common_runtime_root is ...:
        reg_payload["common_runtime_root"] = str(runtime)
    elif common_runtime_root is not None:
        reg_payload["common_runtime_root"] = common_runtime_root
    registry.write_text(json.dumps(reg_payload), encoding="utf-8")
    initialize_canonical_authority(
        runtime,
        GOAL,
        build_todo_runtime_shadow_projection(
            goal_id=GOAL,
            handoff_mode="hard_lease",
            leases=[],
            todos=[
                {
                    "schema_version": "todo_item_v0",
                    "todo_id": TODO,
                    "role": "agent",
                    "status": "open",
                    "done": False,
                    "text": "Validate lease CLI.",
                    "archive_state": "active",
                    "source_section": "Agent Todo",
                    "index": 1,
                    "task_class": "advancement_task",
                    "claimed_by": "peer-a",
                    "required_write_scopes": ["src/**"],
                }
            ],
        ),
        state_path=state,
        provider="file",
    )
    elsewhere = base / "elsewhere"
    elsewhere.mkdir(parents=True, exist_ok=True)
    return project, runtime, registry, elsewhere


@pytest.mark.parametrize("blank_value", ["", "   "])
@pytest.mark.parametrize(
    "action_args",
    [
        ["inspect"],
        ["acquire", "--owner", "peer-a", "--idempotency-key", "k1"],
        ["renew", "--owner", "peer-a", "--idempotency-key", "k1", "--expected-version", "1"],
        [
            "transfer",
            "--owner",
            "peer-a",
            "--idempotency-key",
            "k1",
            "--new-owner",
            "peer-b",
            "--new-idempotency-key",
            "k2",
            "--expected-version",
            "1",
        ],
        ["release", "--owner", "peer-a", "--idempotency-key", "k1", "--expected-version", "1"],
    ],
)
def test_blank_runtime_root_fails_closed(tmp_path: Path, blank_value: str, action_args: list[str]) -> None:
    _project, _runtime, registry, elsewhere = _seed_goal(tmp_path)
    rc, payload, _ = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            blank_value,
            "--format",
            "json",
            "task-lease",
            *action_args,
            "--goal-id",
            GOAL,
            "--todo-id",
            TODO,
        ],
        cwd=elsewhere,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "ValueError"
    assert "--runtime-root" in payload["error"]


@pytest.mark.parametrize("blank_value", ["", "   "])
def test_blank_registry_fails_closed_without_dot_coercion(tmp_path: Path, blank_value: str) -> None:
    _project, _runtime, _registry, elsewhere = _seed_goal(tmp_path)
    rc, payload, _ = _run_cli(
        [
            "--registry",
            blank_value,
            "--format",
            "json",
            "task-lease",
            "inspect",
            "--goal-id",
            GOAL,
            "--todo-id",
            TODO,
        ],
        cwd=elsewhere,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "ValueError"
    assert "--registry" in payload["error"]
    assert "--registry=." not in payload["inspection"]["cli_args"]


def test_invalid_registry_targets_fail_closed(tmp_path: Path) -> None:
    _project, _runtime, _registry, elsewhere = _seed_goal(tmp_path)
    reg_dir = tmp_path / "reg-dir"
    reg_dir.mkdir()
    reg_file = tmp_path / "blocker-file"
    reg_file.write_text("not a dir", encoding="utf-8")

    for target, expected in (
        (str(reg_dir), "not a directory"),
        (str(reg_file / "registry.json"), "must be a directory"),
    ):
        rc, payload, _ = _run_cli(
            [
                "--registry",
                target,
                "--format",
                "json",
                "task-lease",
                "inspect",
                "--goal-id",
                GOAL,
                "--todo-id",
                TODO,
            ],
            cwd=elsewhere,
        )
        assert rc == 1
        assert payload["ok"] is False
        assert payload["error_code"] == "ValueError"
        assert expected in payload["error"]

    if sys.platform in {"darwin", "linux"}:
        broken_reg = tmp_path / "broken-reg.json"
        broken_reg.symlink_to(tmp_path / "missing-reg.json")
        rc, payload, _ = _run_cli(
            [
                "--registry",
                str(broken_reg),
                "--format",
                "json",
                "task-lease",
                "inspect",
                "--goal-id",
                GOAL,
                "--todo-id",
                TODO,
            ],
            cwd=elsewhere,
        )
        assert rc == 1
        assert payload["ok"] is False
        assert payload["error_code"] == "ValueError"
        assert "broken symlink" in payload["error"]

        from loopx.cli import build_parser
        from loopx.cli_commands.task_lease import handle_task_lease_command

        direct_args = build_parser().parse_args(
            ["task-lease", "inspect", "--goal-id", GOAL, "--todo-id", TODO]
        )
        captured: list[dict[str, Any]] = []
        direct_rc = handle_task_lease_command(
            direct_args,
            registry_path=Path("~loopx-missing-account/registry.json"),
            runtime_root_arg=None,
            output_format=lambda _: "json",
            print_payload=lambda item, *_: captured.append(item),
        )
        assert direct_rc == 1
        assert captured[0]["ok"] is False
        assert captured[0]["error_code"] == "ValueError"
        assert "--registry" in str(captured[0]["error"])


def test_invalid_runtime_root_targets_fail_closed(tmp_path: Path) -> None:
    _project, _runtime, registry, elsewhere = _seed_goal(tmp_path)
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("file", encoding="utf-8")

    for target, expected in (
        (str(regular_file), "must be a directory"),
        (str(regular_file / "nested"), "must be a directory"),
    ):
        rc, payload, _ = _run_cli(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                target,
                "--format",
                "json",
                "task-lease",
                "inspect",
                "--goal-id",
                GOAL,
                "--todo-id",
                TODO,
            ],
            cwd=elsewhere,
        )
        assert rc == 1
        assert payload["ok"] is False
        assert payload["error_code"] == "ValueError"
        assert "--runtime-root" in payload["error"]
        assert expected in payload["error"]

    if sys.platform in {"darwin", "linux"}:
        broken = tmp_path / "broken-runtime"
        broken.symlink_to(tmp_path / "missing-target")
        for target, expected in (
            (str(broken), "broken symlink"),
            (str(broken / "nested"), "broken symlink"),
            ("~loopx-missing-account/runtime", "home directory expansion failed"),
        ):
            rc, payload, _ = _run_cli(
                [
                    "--registry",
                    str(registry),
                    "--runtime-root",
                    target,
                    "--format",
                    "json",
                    "task-lease",
                    "inspect",
                    "--goal-id",
                    GOAL,
                    "--todo-id",
                    TODO,
                ],
                cwd=elsewhere,
            )
            assert rc == 1
            assert payload["ok"] is False
            assert payload["error_code"] == "ValueError"
            assert "--runtime-root" in payload["error"]
            assert expected in payload["error"]


def test_relative_runtime_root_anchors_to_registry_project_root_from_other_cwd(tmp_path: Path) -> None:
    project, runtime, registry, elsewhere = _seed_goal(tmp_path, runtime_name="rel-runtime")
    # Place a colliding file in the caller's CWD; anchoring to project root must ignore it.
    cwd_collision = elsewhere / "rel-runtime"
    cwd_collision.write_text("caller cwd file", encoding="utf-8")

    rc, inspected, _ = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "rel-runtime",
            "--format",
            "json",
            "task-lease",
            "inspect",
            "--goal-id",
            GOAL,
            "--todo-id",
            TODO,
        ],
        cwd=elsewhere,
    )
    assert rc == 0, inspected
    assert inspected["ok"] is True
    assert inspected["active"] is False

    rc, acquired, _ = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "rel-runtime",
            "--format",
            "json",
            "task-lease",
            "acquire",
            "--goal-id",
            GOAL,
            "--todo-id",
            TODO,
            "--owner",
            "peer-a",
            "--idempotency-key",
            "anchored-k1",
            "--write-scope",
            "src/**",
            "--expected-version",
            "0",
        ],
        cwd=elsewhere,
    )
    assert rc == 0, acquired
    assert acquired["ok"] is True
    assert acquired["lease"]["version"] == 1
    assert cwd_collision.is_file() and cwd_collision.read_text(encoding="utf-8") == "caller cwd file"
    assert (runtime / "authority").exists()
    assert not (elsewhere / "authority").exists()


def test_isolated_home_tilde_expansion_works_for_registry_and_runtime_root(tmp_path: Path) -> None:
    home = tmp_path / "fake-home"
    home.mkdir()
    _project, _runtime, _registry, elsewhere = _seed_goal(home, runtime_name="rt-home")

    rc, payload, _ = _run_cli(
        [
            "--registry",
            "~/project/.loopx/registry.json",
            "--runtime-root",
            "~/project/rt-home",
            "--format",
            "json",
            "task-lease",
            "inspect",
            "--goal-id",
            GOAL,
            "--todo-id",
            TODO,
        ],
        cwd=elsewhere,
        env={"HOME": str(home)},
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert payload["goal_id"] == GOAL


@pytest.mark.parametrize("bad_common", ["", "   ", 123, ["x"]])
def test_malformed_common_runtime_root_fails_closed_when_not_overridden(
    tmp_path: Path, bad_common: Any
) -> None:
    _project, runtime, registry, elsewhere = _seed_goal(tmp_path, common_runtime_root=bad_common)
    rc, payload, _ = _run_cli(
        [
            "--registry",
            str(registry),
            "--format",
            "json",
            "task-lease",
            "inspect",
            "--goal-id",
            GOAL,
            "--todo-id",
            TODO,
        ],
        cwd=elsewhere,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "ValueError"
    assert "common_runtime_root" in payload["error"]

    # Explicit valid --runtime-root override remains usable.
    rc, ok_payload, _ = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "task-lease",
            "inspect",
            "--goal-id",
            GOAL,
            "--todo-id",
            TODO,
        ],
        cwd=elsewhere,
    )
    assert rc == 0, ok_payload
    assert ok_payload["ok"] is True


def test_file_broken_symlink_and_unknown_user_common_runtime_root_fail_closed(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker-file"
    blocker.write_text("file", encoding="utf-8")
    cases: list[tuple[str, str]] = [
        (str(blocker), "must be a directory"),
        (str(blocker / "sub"), "must be a directory"),
    ]
    if sys.platform in {"darwin", "linux"}:
        broken = tmp_path / "broken-common"
        broken.symlink_to(tmp_path / "no-such-dir")
        cases.extend(
            [
                (str(broken), "broken symlink"),
                ("~loopx-missing-account/rt", "home directory expansion failed"),
            ]
        )

    for index, (bad_common, expected) in enumerate(cases):
        _project, _runtime, registry, elsewhere = _seed_goal(
            tmp_path / f"case-{index}", common_runtime_root=bad_common
        )
        rc, payload, _ = _run_cli(
            [
                "--registry",
                str(registry),
                "--format",
                "json",
                "task-lease",
                "inspect",
                "--goal-id",
                GOAL,
                "--todo-id",
                TODO,
            ],
            cwd=elsewhere,
        )
        assert rc == 1
        assert payload["ok"] is False
        assert payload["error_code"] == "ValueError"
        assert "common_runtime_root" in payload["error"]
        assert expected in payload["error"]


@pytest.mark.parametrize(
    "action,extra_flags,expected_removed",
    [
        ("inspect", ["--owner", ""], "--owner"),
        ("inspect", ["--write-worktree", ""], "--write-worktree"),
        ("inspect", ["--new-owner", ""], "--new-owner"),
        ("inspect", ["--write-scope", ""], "--write-scope"),
        (
            "renew",
            ["--owner", "peer-a", "--idempotency-key", "k1", "--expected-version", "1", "--write-scope", ""],
            "--write-scope",
        ),
        (
            "transfer",
            [
                "--owner",
                "peer-a",
                "--idempotency-key",
                "k1",
                "--new-owner",
                "peer-b",
                "--new-idempotency-key",
                "k2",
                "--expected-version",
                "1",
                "--write-worktree",
                "",
            ],
            "--write-worktree",
        ),
        (
            "release",
            ["--owner", "peer-a", "--idempotency-key", "k1", "--expected-version", "1", "--new-owner", ""],
            "--new-owner",
        ),
    ],
)
def test_unsupported_blank_flags_rejected_with_recovery(
    tmp_path: Path, action: str, extra_flags: list[str], expected_removed: str
) -> None:
    _project, runtime, registry, elsewhere = _seed_goal(tmp_path)
    rc, payload, _ = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "task-lease",
            action,
            "--goal-id",
            GOAL,
            "--todo-id",
            TODO,
            *extra_flags,
        ],
        cwd=elsewhere,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert expected_removed in payload["recovery"]["remove_flags"]
    assert expected_removed not in payload["recovery"]["cli_args"]
    if action == "inspect":
        replayed_rc, replayed, _ = _run_cli(payload["recovery"]["cli_args"], cwd=elsewhere)
        assert replayed_rc == 0, replayed
        assert replayed["ok"] is True


@pytest.mark.parametrize("blank_value", ["", "   "])
def test_blank_required_identity_flags_reported_as_missing(tmp_path: Path, blank_value: str) -> None:
    _project, runtime, registry, elsewhere = _seed_goal(tmp_path)
    rc, payload, _ = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "task-lease",
            "acquire",
            "--goal-id",
            GOAL,
            "--todo-id",
            TODO,
            "--owner",
            blank_value,
            "--idempotency-key",
            blank_value,
        ],
        cwd=elsewhere,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["recovery"]["requires_flags"] == ["--owner", "--idempotency-key"]
    assert "--owner" not in payload["recovery"]["cli_args"]
    assert "--idempotency-key" not in payload["recovery"]["cli_args"]


@pytest.mark.parametrize("bad_scope", ["", "   "])
def test_blank_write_scope_on_acquire_fails_closed(tmp_path: Path, bad_scope: str) -> None:
    _project, runtime, registry, elsewhere = _seed_goal(tmp_path)
    rc, payload, _ = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "task-lease",
            "acquire",
            "--goal-id",
            GOAL,
            "--todo-id",
            TODO,
            "--owner",
            "peer-a",
            "--idempotency-key",
            "k1",
            "--write-scope",
            bad_scope,
        ],
        cwd=elsewhere,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "ValueError"
    assert "--write-scope" in payload["error"]


def test_invalid_write_worktree_on_acquire_fails_closed(tmp_path: Path) -> None:
    _project, runtime, registry, elsewhere = _seed_goal(tmp_path)
    regular_file = tmp_path / "worktree-file"
    regular_file.write_text("file", encoding="utf-8")

    cases: list[tuple[str, str]] = [
        ("", "empty or whitespace-only"),
        ("   ", "empty or whitespace-only"),
        (str(regular_file), "must be a directory"),
    ]
    if sys.platform in {"darwin", "linux"}:
        broken = tmp_path / "broken-worktree"
        broken.symlink_to(tmp_path / "missing-worktree")
        cases.extend(
            [
                (str(broken), "broken symlink"),
                ("~loopx-missing-account/wt", "home directory expansion failed"),
            ]
        )

    for value, expected in cases:
        rc, payload, _ = _run_cli(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "task-lease",
                "acquire",
                "--goal-id",
                GOAL,
                "--todo-id",
                TODO,
                "--owner",
                "peer-a",
                "--idempotency-key",
                "k1",
                "--write-scope",
                "src/**",
                "--write-worktree",
                value,
            ],
            cwd=elsewhere,
        )
        assert rc == 1
        assert payload["ok"] is False
        assert payload["error_code"] == "ValueError"
        assert "--write-worktree" in payload["error"]
        assert expected in payload["error"]

"""CLI and I/O validation regression tests for `loopx checkpoint-context`."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.cli_commands.project_lifecycle_checkpoint_context import (
    handle_checkpoint_context_command,
)
from loopx.control_plane.goals.checkpoint_context_io import read_checkpoint_context
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    TODO_ID,
    TURN_ID,
    _write_fixture,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
UNKNOWN_TILDE_USER = "~loopx-missing-user-xyz"


def _run_entrypoint(
    *args: str,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", *args],
        cwd=str(cwd or REPO_ROOT),
        env=run_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _run_json(
    *args: str,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, object], str]:
    rc, stdout, stderr = _run_entrypoint(*args, cwd=cwd, env=env)
    assert "Traceback" not in stdout
    assert "Traceback" not in stderr
    payload = json.loads(stdout)
    assert isinstance(payload, dict)
    return rc, payload, stderr


def _base_checkpoint_args(registry: Path, runtime: Path) -> list[str]:
    return [
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        "checkpoint-context",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        TURN_ID,
    ]


def _setup_committed_missing_checkpoint(
    root: Path,
    *,
    project_dirname: str = "project",
) -> tuple[Path, Path, Path, Path]:
    project, runtime, registry = _write_fixture(root, provider="sqlite")
    if project_dirname != "project":
        renamed = project.parent / project_dirname
        project.rename(renamed)
        project = renamed
        registry = project / ".loopx/registry.json"
        reg = json.loads(registry.read_text(encoding="utf-8"))
        reg["goals"][0]["repo"] = str(project)
        registry.write_text(json.dumps(reg), encoding="utf-8")
    state_file = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    binding = (
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        TURN_ID,
    )
    for step in (
        (
            "refresh-state",
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            AGENT_ID,
            "--vision-summary",
            "Validate checkpoint CLI boundaries.",
            "--vision-acceptance",
            "All invalid flags and paths fail closed.",
            "--no-global-sync",
            "--suppress-external-sinks",
        ),
        ("quota", "should-run", "--codex-app", "--context-delivery", "off", *binding),
        (
            "refresh-state",
            *binding,
            "--classification",
            "validated_change",
            "--delivery-batch-scale",
            "implementation",
            "--delivery-outcome",
            "outcome_progress",
            "--no-global-sync",
            "--suppress-external-sinks",
        ),
    ):
        rc, payload, _ = _run_json(
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            *step,
            cwd=project,
        )
        assert rc == 0 and payload.get("ok") is True, payload
    return project, runtime, registry, state_file


@pytest.mark.parametrize(
    ("flag", "bad_value", "expected_fragment"),
    [
        ("--goal-id", "", "--goal-id must be non-empty"),
        ("--goal-id", "   ", "--goal-id must be non-empty"),
        ("--goal-id", "bad\nid", "--goal-id contains invalid control characters"),
        ("--goal-id", " goal ", "--goal-id must not have leading or trailing whitespace"),
        ("--agent-id", "", "--agent-id must be non-empty"),
        ("--agent-id", "   ", "--agent-id must be non-empty"),
        ("--agent-id", "a\x1fb", "--agent-id contains invalid control characters"),
        ("--agent-id", " agent ", "--agent-id must not have leading or trailing whitespace"),
        ("--turn-instance-id", "", "--turn-instance-id must be non-empty"),
        ("--turn-instance-id", "   ", "--turn-instance-id must be non-empty"),
        ("--turn-instance-id", "bad turn/id", "turn_instance_id must be"),
        ("--todo-id", "", "--todo-id must be non-empty"),
        ("--todo-id", "   ", "--todo-id must be non-empty"),
        ("--todo-id", "todo\tid", "--todo-id contains invalid control characters"),
        ("--goal-instance-id", "", "--goal-instance-id must be non-empty"),
        ("--goal-instance-id", "   ", "--goal-instance-id must be non-empty"),
        ("--dependency-todo-id", "", "--dependency-todo-id must be non-empty"),
        ("--dependency-todo-id", "   ", "--dependency-todo-id must be non-empty"),
    ],
)
def test_rejects_blank_control_or_padded_identifier_flags(
    tmp_path: Path,
    flag: str,
    bad_value: str,
    expected_fragment: str,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}', encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    args = _base_checkpoint_args(registry, runtime)
    if flag in args:
        idx = args.index(flag)
        args[idx + 1] = bad_value
    else:
        args.extend([flag, bad_value])
    rc, payload, _ = _run_json(*args, cwd=tmp_path)
    assert rc == 1
    assert payload["ok"] is False
    assert expected_fragment in str(payload["error"])


def test_rejects_blank_replan_obligation_id(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}', encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    rc, payload, _ = _run_json(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        "checkpoint-context",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--replan-obligation-id",
        "   ",
        "--turn-instance-id",
        TURN_ID,
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "--replan-obligation-id must be non-empty" in str(payload["error"])


def test_rejects_invalid_project_and_runtime_root_paths_without_leaking_paths(
    tmp_path: Path,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}', encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    regular_file = tmp_path / "secret-regular-file.txt"
    regular_file.write_text("x", encoding="utf-8")
    missing_dir = tmp_path / "secret-missing-dir"
    broken_link = tmp_path / "secret-broken-link"
    broken_link.symlink_to(tmp_path / "does-not-exist-target")

    cases: list[tuple[list[str], str]] = [
        (["--project", ""], "--project must be a non-empty path"),
        (["--project", "   "], "--project must be a non-empty path"),
        (["--project", str(missing_dir)], "--project must point to an existing directory"),
        (["--project", str(regular_file)], "--project must point to an existing directory"),
        (["--project", str(broken_link)], "--project must not be a broken symlink"),
        (["--project", str(regular_file / "child")], "--project parent path must be a directory"),
        (["--project", str(broken_link / "child")], "--project parent path contains a broken symlink"),
        (["--state-file", ""], "--state-file must be a non-empty path"),
        (["--state-file", "   "], "--state-file must be a non-empty path"),
    ]
    for extra, expected in cases:
        rc, payload, _ = _run_json(*_base_checkpoint_args(registry, runtime), *extra, cwd=tmp_path)
        assert rc == 1
        assert payload["ok"] is False
        error = str(payload["error"])
        assert expected in error
        assert str(tmp_path) not in error

    for bad_rt, expected in (
        ("", "--runtime-root must be a non-empty path"),
        ("   ", "--runtime-root must be a non-empty path"),
        (str(regular_file), "--runtime-root must be a directory"),
        (str(broken_link), "--runtime-root must not be a broken symlink"),
        (str(regular_file / "sub"), "--runtime-root parent path must be a directory"),
    ):
        args = _base_checkpoint_args(registry, runtime)
        args[args.index("--runtime-root") + 1] = bad_rt
        rc, payload, _ = _run_json(*args, cwd=tmp_path)
        assert rc == 1
        assert payload["ok"] is False
        error = str(payload["error"])
        assert expected in error
        assert str(tmp_path) not in error


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user expansion check")
def test_unknown_tilde_user_fails_closed_without_traceback(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}', encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    for extra, expected in (
        (["--project", f"{UNKNOWN_TILDE_USER}/proj"], "--project home directory could not be expanded"),
        (["--state-file", f"{UNKNOWN_TILDE_USER}/state.md"], "--state-file home directory could not be expanded"),
    ):
        rc, payload, _ = _run_json(*_base_checkpoint_args(registry, runtime), *extra, cwd=tmp_path)
        assert rc == 1
        assert payload["ok"] is False
        assert expected in str(payload["error"])

    args = _base_checkpoint_args(registry, runtime)
    args[args.index("--runtime-root") + 1] = f"{UNKNOWN_TILDE_USER}/rt"
    rc, payload, _ = _run_json(*args, cwd=tmp_path)
    assert rc == 1
    assert payload["ok"] is False
    assert "--runtime-root home directory could not be expanded" in str(payload["error"])

    # Direct handler call with unknown ~user registry path
    captured: list[dict[str, object]] = []
    ns = argparse.Namespace(
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        turn_instance_id=TURN_ID,
        todo_id=TODO_ID,
        replan_obligation_id=None,
        goal_instance_id=None,
        dependency_todo_id=[],
        runtime_root=None,
        project=None,
        state_file=None,
    )
    rc = handle_checkpoint_context_command(
        ns,
        registry_path=Path(f"{UNKNOWN_TILDE_USER}/registry.json"),
        print_payload=lambda payload, _fmt, _renderer: captured.append(payload),
        output_format=lambda _ns: "json",
    )
    assert rc == 1
    assert captured and captured[0]["ok"] is False
    assert "--registry home directory could not be expanded" in str(captured[0]["error"])


def test_rejects_bad_registry_files_and_common_runtime_root_without_leaking_paths(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    reg_dir = tmp_path / "secret-reg-dir"
    reg_dir.mkdir()
    corrupt_reg = tmp_path / "secret-corrupt.json"
    corrupt_reg.write_text("{broken", encoding="utf-8")
    non_utf8_reg = tmp_path / "secret-nonutf8.json"
    non_utf8_reg.write_bytes(b"\xff\xfe\xfd")
    list_reg = tmp_path / "secret-list.json"
    list_reg.write_text("[]", encoding="utf-8")
    scalar_reg = tmp_path / "secret-scalar.json"
    scalar_reg.write_text("42", encoding="utf-8")
    broken_reg = tmp_path / "secret-broken-reg.json"
    broken_reg.symlink_to(tmp_path / "missing-reg-target.json")
    regular_file = tmp_path / "secret-not-a-dir.txt"
    regular_file.write_text("x", encoding="utf-8")
    bad_rt_file_reg = tmp_path / "bad-rt-file.json"
    bad_rt_file_reg.write_text(
        json.dumps({"common_runtime_root": str(regular_file), "goals": []}),
        encoding="utf-8",
    )

    cases: list[tuple[Path, str]] = [
        (reg_dir, "--registry must be a regular file, not a directory"),
        (broken_reg, "--registry must not be a broken symlink"),
        (corrupt_reg, "--registry must contain valid JSON"),
        (non_utf8_reg, "--registry must be valid UTF-8"),
        (list_reg, "registry"),
        (scalar_reg, "registry"),
    ]
    for reg_path, expected in cases:
        rc, payload, _ = _run_json(*_base_checkpoint_args(reg_path, runtime), cwd=tmp_path)
        assert rc == 1
        assert payload["ok"] is False
        error = str(payload["error"])
        assert expected in error
        assert str(tmp_path) not in error

    # Registry common_runtime_root pointing to a regular file fails closed when --runtime-root is omitted
    rc, payload, _ = _run_json(
        "--registry",
        str(bad_rt_file_reg),
        "--format",
        "json",
        "checkpoint-context",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        TURN_ID,
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "--runtime-root must be a directory" in str(payload["error"])
    assert str(tmp_path) not in str(payload["error"])

    if os.name != "nt":
        bad_rt_tilde_reg = tmp_path / "bad-rt-tilde.json"
        bad_rt_tilde_reg.write_text(
            json.dumps({"common_runtime_root": f"{UNKNOWN_TILDE_USER}/rt", "goals": []}),
            encoding="utf-8",
        )
        rc, payload, _ = _run_json(
            "--registry",
            str(bad_rt_tilde_reg),
            "--format",
            "json",
            "checkpoint-context",
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            AGENT_ID,
            "--todo-id",
            TODO_ID,
            "--turn-instance-id",
            TURN_ID,
            cwd=tmp_path,
        )
        assert rc == 1
        assert payload["ok"] is False
        assert "runtime root home directory could not be expanded" in str(payload["error"])

    if hasattr(os, "mkfifo"):
        fifo_reg = tmp_path / "secret-reg.fifo"
        os.mkfifo(fifo_reg)
        rc, payload, _ = _run_json(*_base_checkpoint_args(fifo_reg, runtime), cwd=tmp_path)
        assert rc == 1
        assert payload["ok"] is False
        assert "--registry must be a regular file" in str(payload["error"])
        assert str(tmp_path) not in str(payload["error"])


def test_rejects_escaping_directory_broken_fifo_and_non_utf8_state_file(
    tmp_path: Path,
) -> None:
    project, runtime, registry, state_file = _setup_committed_missing_checkpoint(tmp_path)
    outside = tmp_path / "outside-secret.md"
    outside.write_text("# outside\n", encoding="utf-8")
    subdir = project / "state-dir"
    subdir.mkdir()
    broken_state = project / "broken-state.md"
    broken_state.symlink_to(project / "missing-state-target.md")
    missing_state = project / "missing-state.md"

    # Escaping --state-file must not leak either absolute path
    rc, payload, _ = _run_json(
        *_base_checkpoint_args(registry, runtime),
        "--project",
        str(project),
        "--state-file",
        str(outside),
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["error"] == "--state-file must stay within the project root"
    assert str(tmp_path) not in str(payload["error"])

    for bad_state, expected in (
        (subdir, "--state-file must be a regular file, not a directory"),
        (broken_state, "--state-file must not be a broken symlink"),
        (missing_state, "--state-file must point to an existing regular file"),
    ):
        rc, payload, _ = _run_json(
            *_base_checkpoint_args(registry, runtime),
            "--project",
            str(project),
            "--state-file",
            str(bad_state),
            cwd=tmp_path,
        )
        assert rc == 1
        assert payload["ok"] is False
        error = str(payload["error"])
        assert expected in error
        assert str(tmp_path) not in error

    if hasattr(os, "mkfifo"):
        fifo_state = project / "state.fifo"
        os.mkfifo(fifo_state)
        rc, payload, _ = _run_json(
            *_base_checkpoint_args(registry, runtime),
            "--project",
            str(project),
            "--state-file",
            str(fifo_state),
            cwd=tmp_path,
        )
        assert rc == 1
        assert payload["ok"] is False
        assert "--state-file must be a regular file" in str(payload["error"])
        assert str(tmp_path) not in str(payload["error"])

    # Corrupt non-UTF-8 active state file fails cleanly without path leak
    state_file.write_bytes(b"\xff\xfe\xfd")
    rc, payload, _ = _run_json(*_base_checkpoint_args(registry, runtime), cwd=tmp_path)
    assert rc == 1
    assert payload["ok"] is False
    assert "active goal state file must be valid UTF-8" in str(payload["error"])
    assert str(tmp_path) not in str(payload["error"])


def test_markdown_format_renders_validation_error(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}', encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    rc, stdout, stderr = _run_entrypoint(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime),
        "--format",
        "markdown",
        "checkpoint-context",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "   ",
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        TURN_ID,
        cwd=tmp_path,
    )
    assert rc == 1
    assert "Traceback" not in stderr
    assert "# LoopX Checkpoint Context" in stdout
    assert "--agent-id must be non-empty" in stdout


def test_positive_home_tilde_symlinks_bom_and_trailing_space_paths(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    work_root = fake_home / "work"
    work_root.mkdir()
    project, runtime, registry, state_file = _setup_committed_missing_checkpoint(
        work_root,
        project_dirname="proj " if os.name != "nt" else "proj",
    )
    # UTF-8 BOM in active state file must remain readable
    original_text = state_file.read_text(encoding="utf-8")
    state_file.write_bytes(b"\xef\xbb\xbf" + original_text.encode("utf-8"))

    # Symlink to project and symlink to state file inside project
    project_link = fake_home / "project-link"
    project_link.symlink_to(project)
    state_link = project / "state-link.md"
    state_link.symlink_to(state_file)

    env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}
    rel_project = project.relative_to(fake_home).as_posix()
    rel_runtime = runtime.relative_to(fake_home).as_posix()
    rc, payload, _ = _run_json(
        "--registry",
        str(registry),
        "--runtime-root",
        f"~/{rel_runtime}",
        "--format",
        "json",
        "checkpoint-context",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        TURN_ID,
        "--project",
        f"~/{rel_project}",
        "--state-file",
        "state-link.md",
        cwd=tmp_path,
        env=env,
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert payload["read_context_id"]


def test_direct_read_checkpoint_context_rejects_missing_or_dual_binding(
    tmp_path: Path,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="requires --todo-id or --replan-obligation-id"):
        read_checkpoint_context(
            registry_path=registry,
            runtime_root_override=None,
            goal_id=GOAL_ID,
            agent_id=AGENT_ID,
            todo_id=None,
            turn_instance_id=TURN_ID,
            replan_obligation_id=None,
        )
    with pytest.raises(ValueError, match="cannot be combined with --replan-obligation-id"):
        read_checkpoint_context(
            registry_path=registry,
            runtime_root_override=None,
            goal_id=GOAL_ID,
            agent_id=AGENT_ID,
            todo_id=TODO_ID,
            turn_instance_id=TURN_ID,
            replan_obligation_id="replan_1",
        )

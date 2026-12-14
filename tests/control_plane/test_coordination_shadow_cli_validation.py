from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest


def _write_registry(tmp_path: Path, *, goal_id: str = "goal-a") -> tuple[Path, Path, Path]:
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    state_file = project / "ACTIVE_GOAL_STATE.md"
    state_file.write_text(
        f"---\nstatus: active\nowner_mode: goal\nadapter_id: {goal_id}\n---\n\n# Active Goal State\n",
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(parents=True, exist_ok=True)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "project": str(project),
                        "state_file": str(state_file),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry, runtime_root, project


def _run_cli(
    *args: str,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    merged_env = dict(os.environ)
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", *args],
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert "Traceback" not in proc.stdout
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return proc, payload


@pytest.mark.parametrize("bad_goal_id", ["", "   ", "../evil", "a/b"])
def test_coordination_shadow_rejects_blank_and_traversal_goal_id(
    tmp_path: Path,
    bad_goal_id: str,
) -> None:
    registry, runtime_root, _project = _write_registry(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    proc, payload = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "coordination-shadow",
        "inspect",
        "--goal-id",
        bad_goal_id,
        cwd=outside,
    )

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "ValueError"
    assert "goal" in payload["error"].lower()
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    ("top_args", "action_args", "expected_fragment"),
    [
        (["--runtime-root", ""], ["inspect", "--goal-id", "goal-a"], "--runtime-root"),
        (["--runtime-root", "   "], ["inspect", "--goal-id", "goal-a"], "--runtime-root"),
        ([], ["inspect", "--goal-id", "goal-a", "--project", ""], "--project"),
        ([], ["inspect", "--goal-id", "goal-a", "--project", "   "], "--project"),
        ([], ["inspect", "--goal-id", "goal-a", "--state-file", ""], "--state-file"),
        ([], ["inspect", "--goal-id", "goal-a", "--state-file", "   "], "--state-file"),
        ([], ["promote", "--goal-id", "goal-a", "--reviewed-plan", ""], "--reviewed-plan"),
        ([], ["recover-promotion", "--goal-id", "goal-a", "--reviewed-plan", "   "], "--reviewed-plan"),
        (
            [],
            [
                "prepare-import",
                "--goal-id",
                "goal-a",
                "--operation-id",
                "op-1",
                "--provider",
                "file",
                "--target-handoff-mode",
                "soft_claim",
                "--backup-manifest",
                "",
            ],
            "--backup-manifest",
        ),
        (
            [],
            [
                "prepare-import",
                "--goal-id",
                "goal-a",
                "--operation-id",
                "   ",
                "--provider",
                "file",
                "--target-handoff-mode",
                "soft_claim",
            ],
            "--operation-id",
        ),
        (
            [],
            [
                "apply-import",
                "--goal-id",
                "goal-a",
                "--operation-id",
                "op-1",
                "--plan-sha256",
                "   ",
                "--execute",
                "--writers-stopped",
            ],
            "--plan-sha256",
        ),
        (
            [],
            [
                "recover-import",
                "--goal-id",
                "goal-a",
                "--operation-id",
                "",
                "--plan-sha256",
                "abc",
                "--execute",
            ],
            "--operation-id",
        ),
        ([], ["read-candidate", "--goal-id", "goal-a", "--todo-id", ""], "--todo-id"),
        ([], ["read-candidate", "--goal-id", "goal-a", "--todo-id", "   "], "--todo-id"),
        ([], ["rollback", "--goal-id", "goal-a", "--provider-revision", ""], "--provider-revision"),
        ([], ["rollback", "--goal-id", "goal-a", "--bootstrap-operation-id", "   "], "--bootstrap-operation-id"),
        ([], ["qualify", "--goal-id", "goal-a", "--minimum-operations", "0"], "--minimum-operations"),
        ([], ["qualify", "--goal-id", "goal-a", "--minimum-operations", "-2"], "--minimum-operations"),
        ([], ["qualify", "--goal-id", "goal-a", "--require-event-kind", "   "], "--require-event-kind"),
        ([], ["promote", "--goal-id", "goal-a", "--minimum-operations", "0"], "--minimum-operations"),
        ([], ["promote", "--goal-id", "goal-a", "--require-event-kind", ""], "--require-event-kind"),
    ],
)
def test_coordination_shadow_rejects_blank_flags_and_invalid_bounds(
    tmp_path: Path,
    top_args: list[str],
    action_args: list[str],
    expected_fragment: str,
) -> None:
    registry, runtime_root, _project = _write_registry(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    base_args = ["--registry", str(registry)]
    if not top_args:
        base_args += ["--runtime-root", str(runtime_root)]
    else:
        base_args += top_args

    proc, payload = _run_cli(
        *base_args,
        "coordination-shadow",
        *action_args,
        cwd=outside,
    )

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "ValueError"
    assert expected_fragment in payload["error"]
    assert list(outside.iterdir()) == []


def test_coordination_shadow_rejects_invalid_path_types_and_broken_symlinks(
    tmp_path: Path,
) -> None:
    registry, runtime_root, _project = _write_registry(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    regular_file = tmp_path / "regular-file"
    regular_file.write_text("content\n", encoding="utf-8")
    directory = tmp_path / "some-dir"
    directory.mkdir()
    broken_link = tmp_path / "broken-link"
    broken_link.symlink_to(tmp_path / "missing-target")

    # Directory flags: --project and --runtime-root reject regular file and broken symlink
    for bad_path, expected in ((regular_file, "regular file"), (broken_link, "broken symbolic link")):
        proc_proj, payload_proj = _run_cli(
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "coordination-shadow",
            "inspect",
            "--goal-id",
            "goal-a",
            "--project",
            str(bad_path),
            cwd=outside,
        )
        assert proc_proj.returncode == 1
        assert payload_proj["ok"] is False
        assert "--project" in payload_proj["error"]
        assert expected in payload_proj["error"]

        proc_rt, payload_rt = _run_cli(
            "--registry",
            str(registry),
            "--runtime-root",
            str(bad_path),
            "coordination-shadow",
            "inspect",
            "--goal-id",
            "goal-a",
            cwd=outside,
        )
        assert proc_rt.returncode == 1
        assert payload_rt["ok"] is False
        assert "--runtime-root" in payload_rt["error"]
        assert expected in payload_rt["error"]

    # File flags: --state-file, --reviewed-plan, --backup-manifest, --registry reject directory and broken symlink
    for bad_path, expected in ((directory, "directory"), (broken_link, "broken symbolic link")):
        proc_state, payload_state = _run_cli(
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "coordination-shadow",
            "inspect",
            "--goal-id",
            "goal-a",
            "--state-file",
            str(bad_path),
            cwd=outside,
        )
        assert proc_state.returncode == 1
        assert payload_state["ok"] is False
        assert "--state-file" in payload_state["error"]
        assert expected in payload_state["error"]

        proc_plan, payload_plan = _run_cli(
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "coordination-shadow",
            "recover-promotion",
            "--goal-id",
            "goal-a",
            "--reviewed-plan",
            str(bad_path),
            cwd=outside,
        )
        assert proc_plan.returncode == 1
        assert payload_plan["ok"] is False
        assert "--reviewed-plan" in payload_plan["error"]
        assert expected in payload_plan["error"]

        proc_manifest, payload_manifest = _run_cli(
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "coordination-shadow",
            "prepare-import",
            "--goal-id",
            "goal-a",
            "--operation-id",
            "op-1",
            "--provider",
            "file",
            "--target-handoff-mode",
            "soft_claim",
            "--backup-manifest",
            str(bad_path),
            cwd=outside,
        )
        assert proc_manifest.returncode == 1
        assert payload_manifest["ok"] is False
        assert "--backup-manifest" in payload_manifest["error"]
        assert expected in payload_manifest["error"]

        proc_reg, payload_reg = _run_cli(
            "--registry",
            str(bad_path),
            "--runtime-root",
            str(runtime_root),
            "coordination-shadow",
            "inspect",
            "--goal-id",
            "goal-a",
            cwd=outside,
        )
        assert proc_reg.returncode == 1
        assert payload_reg["ok"] is False
        assert "--registry" in payload_reg["error"]
        assert expected in payload_reg["error"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX ~user expansion behavior")
@pytest.mark.parametrize(
    ("top_args", "action_args", "expected_fragment"),
    [
        (
            ["--runtime-root", "~loopx-missing-account/runtime"],
            ["inspect", "--goal-id", "goal-a"],
            "--runtime-root",
        ),
        (
            [],
            ["inspect", "--goal-id", "goal-a", "--project", "~loopx-missing-account/proj"],
            "--project",
        ),
        (
            [],
            ["inspect", "--goal-id", "goal-a", "--state-file", "~loopx-missing-account/ACTIVE_GOAL_STATE.md"],
            "--state-file",
        ),
        (
            [],
            ["recover-promotion", "--goal-id", "goal-a", "--reviewed-plan", "~loopx-missing-account/plan.json"],
            "--reviewed-plan",
        ),
        (
            [],
            [
                "prepare-import",
                "--goal-id",
                "goal-a",
                "--operation-id",
                "op-1",
                "--provider",
                "file",
                "--target-handoff-mode",
                "soft_claim",
                "--backup-manifest",
                "~loopx-missing-account/backup.json",
            ],
            "--backup-manifest",
        ),
    ],
)
def test_coordination_shadow_unresolvable_tilde_user_returns_structured_error(
    tmp_path: Path,
    top_args: list[str],
    action_args: list[str],
    expected_fragment: str,
) -> None:
    registry, runtime_root, _project = _write_registry(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    base_args = ["--registry", str(registry)]
    if not top_args:
        base_args += ["--runtime-root", str(runtime_root)]
    else:
        base_args += top_args

    proc, payload = _run_cli(
        *base_args,
        "coordination-shadow",
        *action_args,
        cwd=outside,
    )

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "ValueError"
    assert expected_fragment in payload["error"]
    assert "home directory" in payload["error"]


def test_coordination_shadow_expands_tilde_for_reviewed_plan_and_project_paths(
    tmp_path: Path,
) -> None:
    registry, runtime_root, _project = _write_registry(tmp_path)
    fake_home = tmp_path / "fake-home"
    proj_in_home = fake_home / "proj"
    proj_in_home.mkdir(parents=True)
    state_in_home = proj_in_home / "ACTIVE_GOAL_STATE.md"
    state_in_home.write_text("# Active Goal State\n", encoding="utf-8")
    plan_in_home = fake_home / "reviewed-plan.json"
    plan_in_home.write_text("[]", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}

    # Expanding ~/reviewed-plan.json reaches JSON object validation instead of FileNotFoundError.
    proc_plan, payload_plan = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "coordination-shadow",
        "recover-promotion",
        "--goal-id",
        "goal-a",
        "--reviewed-plan",
        "~/reviewed-plan.json",
        cwd=outside,
        env=env,
    )
    assert proc_plan.returncode == 1
    assert payload_plan["ok"] is False
    assert payload_plan["error_code"] == "ValueError"
    assert "JSON object" in payload_plan["error"]

    # Expanding ~/proj and ~/proj/ACTIVE_GOAL_STATE.md passes path validation and reaches shadow config.
    proc_inspect, payload_inspect = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "coordination-shadow",
        "inspect",
        "--goal-id",
        "goal-a",
        "--project",
        "~/proj",
        "--state-file",
        "~/proj/ACTIVE_GOAL_STATE.md",
        cwd=outside,
        env=env,
    )
    assert proc_inspect.returncode == 1
    assert payload_inspect["ok"] is False
    assert payload_inspect["error_code"] == "coordination_shadow_not_enabled"
    assert list(outside.iterdir()) == []


def test_coordination_shadow_rejects_broken_and_file_parent_ancestors_allows_valid_symlink_parent(
    tmp_path: Path,
) -> None:
    registry, runtime_root, _project = _write_registry(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    broken_link = tmp_path / "broken-parent"
    broken_link.symlink_to(tmp_path / "missing-target")
    regular_file = tmp_path / "regular-parent"
    regular_file.write_text("file\n", encoding="utf-8")
    valid_target = tmp_path / "valid-target"
    valid_target.mkdir()
    valid_link = tmp_path / "valid-parent"
    valid_link.symlink_to(valid_target)

    for parent, fragment in ((broken_link, "broken symbolic link"), (regular_file, "regular file")):
        proc_proj, payload_proj = _run_cli(
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "coordination-shadow",
            "inspect",
            "--goal-id",
            "goal-a",
            "--project",
            str(parent / "new-proj"),
            cwd=outside,
        )
        assert proc_proj.returncode == 1
        assert payload_proj["ok"] is False
        assert "--project" in payload_proj["error"]
        assert fragment in payload_proj["error"]

        proc_rt, payload_rt = _run_cli(
            "--registry",
            str(registry),
            "--runtime-root",
            str(parent / "new-rt"),
            "coordination-shadow",
            "inspect",
            "--goal-id",
            "goal-a",
            cwd=outside,
        )
        assert proc_rt.returncode == 1
        assert payload_rt["ok"] is False
        assert "--runtime-root" in payload_rt["error"]
        assert fragment in payload_rt["error"]

    proc_ok, payload_ok = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(valid_link / "new-rt"),
        "coordination-shadow",
        "inspect",
        "--goal-id",
        "goal-a",
        "--project",
        str(valid_link / "new-proj"),
        cwd=outside,
    )
    assert proc_ok.returncode == 1
    assert payload_ok["ok"] is False
    assert payload_ok["error_code"] == "coordination_shadow_not_enabled"
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("rel_path", ["missing/../broken", "missing/../broken/child"])
def test_coordination_shadow_rejects_broken_link_via_missing_dotdot(
    tmp_path: Path,
    rel_path: str,
) -> None:
    registry, runtime_root, _project = _write_registry(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    absent = outside / "absent"
    (outside / "broken").symlink_to(absent)

    proc, payload = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "coordination-shadow",
        "inspect",
        "--goal-id",
        "goal-a",
        "--project",
        rel_path,
        cwd=outside,
    )
    assert proc.returncode == 1
    assert payload["ok"] is False
    assert "--project" in payload["error"]
    assert "broken symbolic link" in payload["error"]
    assert not absent.exists()

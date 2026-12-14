"""CLI input and path-validation tests for promotion-gate, promotion-readiness, and upgrade-plan."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_REGISTRY", "LOOPX_RUNTIME_ROOT"}
    }
    if env:
        run_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=str(cwd),
        env=run_env,
        capture_output=True,
        text=True,
        check=False,
    )


def _command_tail(command: str) -> list[str]:
    if command == "promotion-readiness":
        return ["promotion-readiness", "record", "--dashboard-readiness", "skipped"]
    return [command]


@pytest.mark.parametrize(
    "command",
    ["promotion-gate", "promotion-readiness", "upgrade-plan"],
)
@pytest.mark.parametrize("blank_value", ["", "   "])
def test_blank_runtime_root_fails_closed(
    tmp_path: Path,
    command: str,
    blank_value: str,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}\n', encoding="utf-8")

    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            blank_value,
            *_command_tail(command),
        ],
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--runtime-root" in payload["error"]


@pytest.mark.parametrize(
    "command",
    ["promotion-gate", "promotion-readiness", "upgrade-plan"],
)
@pytest.mark.parametrize("blank_value", ["", "   "])
def test_blank_registry_fails_closed(
    tmp_path: Path,
    command: str,
    blank_value: str,
) -> None:
    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            blank_value,
            *_command_tail(command),
        ],
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--registry" in payload["error"]


@pytest.mark.parametrize(
    "command",
    ["promotion-gate", "promotion-readiness", "upgrade-plan"],
)
def test_invalid_runtime_root_targets_and_unknown_tilde_user_fail_closed(
    tmp_path: Path,
    command: str,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}\n', encoding="utf-8")
    regular_file = tmp_path / "not_a_dir.txt"
    regular_file.write_text("file\n", encoding="utf-8")
    broken_link = tmp_path / "broken_rt"
    broken_link.symlink_to(tmp_path / "missing_target")

    bad_targets = [
        ("~loopx-missing-account/rt", "invalid --runtime-root path"),
        (str(regular_file), "must be a directory path"),
        (str(regular_file / "nested"), "non-directory ancestor"),
        (str(broken_link), "broken symlink"),
    ]
    for bad_target, expected_fragment in bad_targets:
        proc = _run_cli(
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "--runtime-root",
                bad_target,
                *_command_tail(command),
            ],
            cwd=tmp_path,
        )
        assert proc.returncode == 1
        assert "Traceback" not in proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert expected_fragment in payload["error"]


@pytest.mark.parametrize(
    "command",
    ["promotion-gate", "promotion-readiness", "upgrade-plan"],
)
@pytest.mark.parametrize(
    "bad_common_runtime_root",
    ["", "   ", 123, ["a"], "~loopx-missing-account/rt"],
)
def test_malformed_common_runtime_root_fails_closed(
    tmp_path: Path,
    command: str,
    bad_common_runtime_root: object,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"common_runtime_root": bad_common_runtime_root, "goals": []}),
        encoding="utf-8",
    )

    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            *_command_tail(command),
        ],
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "common_runtime_root" in payload["error"]


@pytest.mark.parametrize("bad_manifest", ["", "   ", "~loopx-missing-account/m.json"])
def test_upgrade_plan_blank_or_unknown_tilde_manifest_fails_closed(
    tmp_path: Path,
    bad_manifest: str,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}\n', encoding="utf-8")

    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "upgrade-plan",
            "--installed-manifest",
            bad_manifest,
        ],
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--installed-manifest" in payload["error"]


def test_upgrade_plan_directory_and_broken_symlink_manifest_fail_closed(
    tmp_path: Path,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}\n', encoding="utf-8")
    manifest_dir = tmp_path / "manifest_dir"
    manifest_dir.mkdir()
    broken_manifest = tmp_path / "broken_manifest.json"
    broken_manifest.symlink_to(tmp_path / "missing_manifest.json")

    for target, expected in [
        (manifest_dir, "not a directory"),
        (broken_manifest, "broken symlink"),
    ]:
        proc = _run_cli(
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "upgrade-plan",
                "--installed-manifest",
                str(target),
            ],
            cwd=tmp_path,
        )
        assert proc.returncode == 1
        assert "Traceback" not in proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert expected in payload["error"]


@pytest.mark.parametrize("bad_cli_bin", ["", "   "])
def test_upgrade_plan_blank_cli_bin_fails_closed(
    tmp_path: Path,
    bad_cli_bin: str,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}\n', encoding="utf-8")

    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "upgrade-plan",
            "--cli-bin",
            bad_cli_bin,
        ],
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--cli-bin" in payload["error"]


@pytest.mark.parametrize(
    "bad_goal_id",
    ["", "   ", ".", "..", "../evil", "nested/goal", "nested\\goal"],
)
def test_upgrade_plan_blank_or_traversal_goal_id_fails_closed(
    tmp_path: Path,
    bad_goal_id: str,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}\n', encoding="utf-8")

    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "upgrade-plan",
            "--goal-id",
            bad_goal_id,
        ],
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False


def test_relative_common_runtime_root_anchors_to_project_from_other_cwd_and_tilde_paths_expand(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    (project / ".loopx").mkdir(parents=True)
    registry = project / ".loopx" / "registry.json"
    registry.write_text(
        json.dumps({"common_runtime_root": ".loopx-rt", "goals": []}),
        encoding="utf-8",
    )
    other_cwd = tmp_path / "other-cwd"
    other_cwd.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    manifest_file = fake_home / "manifest.json"
    manifest_file.write_text('{"entries": []}\n', encoding="utf-8")
    expected_runtime = (project / ".loopx-rt").resolve()

    record_proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "promotion-readiness",
            "record",
            "--dashboard-readiness",
            "skipped",
            "--execute",
        ],
        cwd=other_cwd,
        env={"HOME": str(fake_home)},
    )
    assert record_proc.returncode == 0, record_proc.stdout + record_proc.stderr
    record_payload = json.loads(record_proc.stdout)
    assert record_payload["ok"] is True
    assert Path(record_payload["runtime_root"]).resolve() == expected_runtime
    assert not (other_cwd / ".loopx-rt").exists()

    gate_proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "promotion-gate",
        ],
        cwd=other_cwd,
        env={"HOME": str(fake_home)},
    )
    assert gate_proc.returncode == 0, gate_proc.stdout + gate_proc.stderr
    gate_payload = json.loads(gate_proc.stdout)
    assert gate_payload["ok"] is True
    assert gate_payload["gate_state"] == "ready"
    assert gate_payload["can_promote"] is True
    assert Path(gate_payload["runtime_root"]).resolve() == expected_runtime

    plan_proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "upgrade-plan",
            "--installed-manifest",
            "~/manifest.json",
            "--cli-bin",
            "  loopx-canary  ",
            "--goal-id",
            "  goal-alpha  ",
        ],
        cwd=other_cwd,
        env={"HOME": str(fake_home)},
    )
    assert plan_proc.returncode == 0, plan_proc.stdout + plan_proc.stderr
    plan_payload = json.loads(plan_proc.stdout)
    assert plan_payload["ok"] is True
    assert Path(plan_payload["runtime_root"]).resolve() == expected_runtime
    assert plan_payload["cli_bin"] == "loopx-canary"
    assert plan_payload["installed_manifest"]["available"] is True
    assert Path(plan_payload["installed_manifest"]["path"]).resolve() == manifest_file.resolve()

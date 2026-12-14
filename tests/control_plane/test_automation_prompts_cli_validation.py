from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from loopx.cli_commands import automation_prompts
from loopx.control_plane.heartbeat.automation_upgrade import SCHEMA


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
        check=False,
    )
    assert "Traceback" not in proc.stdout
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return proc, payload


@pytest.mark.parametrize(
    ("extra_args", "expected_fragment"),
    [
        (["--cli-bin", ""], "--cli-bin"),
        (["--cli-bin", "   "], "--cli-bin"),
        (["--automation-id", ""], "--automation-id"),
        (["--automation-id", "   "], "--automation-id"),
        (["--codex-home", ""], "--codex-home"),
        (["--codex-home", "   "], "--codex-home"),
    ],
)
def test_sync_installed_rejects_blank_cli_arguments(
    tmp_path: Path,
    extra_args: list[str],
    expected_fragment: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"

    proc, payload = _run_cli(
        "--registry",
        str(registry),
        "automation-prompts",
        "sync-installed",
        *extra_args,
        cwd=outside,
    )

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("blank_value", ["", "   "])
def test_runtime_root_rejects_blank_values(tmp_path: Path, blank_value: str) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()

    proc, payload = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        blank_value,
        "automation-prompts",
        "sync-installed",
        "--codex-home",
        str(codex_home),
        cwd=outside,
    )

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert "--runtime-root" in payload["error"]
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("blank_value", ["", "   "])
def test_plan_and_sync_execute_reject_blank_plan_file(
    tmp_path: Path,
    blank_value: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()

    for subargs in (
        ["plan", "--codex-home", str(codex_home), "--plan-file", blank_value],
        [
            "sync-installed",
            "--execute",
            "--codex-home",
            str(codex_home),
            "--plan-file",
            blank_value,
        ],
    ):
        proc, payload = _run_cli(
            "--registry",
            str(registry),
            "automation-prompts",
            *subargs,
            cwd=outside,
        )
        assert proc.returncode == 1
        assert payload["ok"] is False
        assert "--plan-file" in payload["error"]
        assert list(outside.iterdir()) == []


def test_codex_home_rejects_regular_file_and_broken_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("file-content\n", encoding="utf-8")
    broken_link = tmp_path / "broken-codex-home"
    broken_link.symlink_to(tmp_path / "missing-target")

    proc_file, payload_file = _run_cli(
        "--registry",
        str(registry),
        "automation-prompts",
        "sync-installed",
        "--codex-home",
        str(regular_file),
        cwd=outside,
    )
    assert proc_file.returncode == 1
    assert payload_file["ok"] is False
    assert "--codex-home" in payload_file["error"]
    assert "regular file" in payload_file["error"]

    proc_link, payload_link = _run_cli(
        "--registry",
        str(registry),
        "automation-prompts",
        "sync-installed",
        "--codex-home",
        str(broken_link),
        cwd=outside,
    )
    assert proc_link.returncode == 1
    assert payload_link["ok"] is False
    assert "--codex-home" in payload_link["error"]
    assert "broken symbolic link" in payload_link["error"]


def test_runtime_root_rejects_regular_file_and_broken_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    regular_file = tmp_path / "runtime-file"
    regular_file.write_text("data\n", encoding="utf-8")
    broken_link = tmp_path / "broken-runtime"
    broken_link.symlink_to(tmp_path / "missing-runtime-target")

    proc_file, payload_file = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(regular_file),
        "automation-prompts",
        "sync-installed",
        "--codex-home",
        str(codex_home),
        cwd=outside,
    )
    assert proc_file.returncode == 1
    assert payload_file["ok"] is False
    assert "--runtime-root" in payload_file["error"]
    assert "regular file" in payload_file["error"]

    proc_link, payload_link = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(broken_link),
        "automation-prompts",
        "sync-installed",
        "--codex-home",
        str(codex_home),
        cwd=outside,
    )
    assert proc_link.returncode == 1
    assert payload_link["ok"] is False
    assert "--runtime-root" in payload_link["error"]
    assert "broken symbolic link" in payload_link["error"]


def test_registry_rejects_directory_and_broken_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    registry_dir = tmp_path / "registry-dir"
    registry_dir.mkdir()
    broken_registry = tmp_path / "broken-registry.json"
    broken_registry.symlink_to(tmp_path / "missing-registry.json")

    proc_dir, payload_dir = _run_cli(
        "--registry",
        str(registry_dir),
        "automation-prompts",
        "sync-installed",
        "--codex-home",
        str(codex_home),
        cwd=outside,
    )
    assert proc_dir.returncode == 1
    assert payload_dir["ok"] is False
    assert "--registry" in payload_dir["error"]
    assert "directory" in payload_dir["error"]

    proc_link, payload_link = _run_cli(
        "--registry",
        str(broken_registry),
        "automation-prompts",
        "sync-installed",
        "--codex-home",
        str(codex_home),
        cwd=outside,
    )
    assert proc_link.returncode == 1
    assert payload_link["ok"] is False
    assert "--registry" in payload_link["error"]
    assert "broken symbolic link" in payload_link["error"]


def test_plan_file_rejects_directory_and_broken_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    plan_dir = tmp_path / "plan-dir"
    plan_dir.mkdir()
    broken_plan = tmp_path / "broken-plan.json"
    broken_plan.symlink_to(tmp_path / "missing-plan.json")

    for action_args in (
        ["plan", "--codex-home", str(codex_home)],
        ["sync-installed", "--execute", "--codex-home", str(codex_home)],
    ):
        proc_dir, payload_dir = _run_cli(
            "--registry",
            str(registry),
            "automation-prompts",
            *action_args,
            "--plan-file",
            str(plan_dir),
            cwd=outside,
        )
        assert proc_dir.returncode == 1
        assert payload_dir["ok"] is False
        assert "--plan-file" in payload_dir["error"]
        assert "directory" in payload_dir["error"]

        proc_link, payload_link = _run_cli(
            "--registry",
            str(registry),
            "automation-prompts",
            *action_args,
            "--plan-file",
            str(broken_plan),
            cwd=outside,
        )
        assert proc_link.returncode == 1
        assert payload_link["ok"] is False
        assert "--plan-file" in payload_link["error"]
        assert "broken symbolic link" in payload_link["error"]


@pytest.mark.parametrize(
    ("json_text", "extra_args", "expected_fragment"),
    [
        ("[]", [], "JSON object"),
        ('"not-an-object"', [], "JSON object"),
        ('{"entries": "not-a-list"}', ["--automation-id", "watch"], "entries"),
        ('{"entries": [123]}', ["--automation-id", "watch"], "entries"),
        ('{"entries": [{}]}', ["--automation-id", "watch"], "entries"),
    ],
)
def test_sync_installed_execute_rejects_malformed_plan_json(
    tmp_path: Path,
    json_text: str,
    extra_args: list[str],
    expected_fragment: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    plan_file = tmp_path / "bad-plan.json"
    plan_file.write_text(json_text, encoding="utf-8")

    proc, payload = _run_cli(
        "--registry",
        str(registry),
        "automation-prompts",
        "sync-installed",
        "--execute",
        "--codex-home",
        str(codex_home),
        "--plan-file",
        str(plan_file),
        *extra_args,
        cwd=outside,
    )

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]
    assert "AttributeError" not in payload["error"]


def test_apply_rejects_non_object_and_malformed_entries_plan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(automation_prompts, "_require_offline", lambda: None)
    registry = tmp_path / "registry.json"
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()

    list_plan = tmp_path / "list-plan.json"
    list_plan.write_text("[]", encoding="utf-8")
    args = argparse.Namespace(
        action="apply",
        codex_home=str(codex_home),
        plan_file=str(list_plan),
        automation_id=[],
        cli_bin="loopx",
        execute=True,
        offline=True,
        runtime_root=None,
    )
    with pytest.raises(ValueError, match="JSON object"):
        automation_prompts.run(args, registry)

    bad_entries_plan = tmp_path / "bad-entries.json"
    bad_entries_plan.write_text(
        json.dumps(
            {
                "schema_version": SCHEMA,
                "codex_home": str(codex_home.resolve()),
                "entries": "invalid",
            }
        ),
        encoding="utf-8",
    )
    args.plan_file = str(bad_entries_plan)
    with pytest.raises(ValueError, match="entries"):
        automation_prompts.run(args, registry)


@pytest.mark.skipif(os.name != "posix", reason="POSIX ~user expansion behavior")
@pytest.mark.parametrize(
    ("cli_args", "expected_fragment"),
    [
        (
            [
                "automation-prompts",
                "sync-installed",
                "--codex-home",
                "~loopx-missing-account/codex",
            ],
            "--codex-home",
        ),
        (
            [
                "automation-prompts",
                "sync-installed",
                "--execute",
                "--plan-file",
                "~loopx-missing-account/plan.json",
            ],
            "--plan-file",
        ),
        (
            [
                "--runtime-root",
                "~loopx-missing-account/runtime",
                "automation-prompts",
                "sync-installed",
            ],
            "--runtime-root",
        ),
    ],
)
def test_unresolvable_tilde_user_returns_structured_error(
    tmp_path: Path,
    cli_args: list[str],
    expected_fragment: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"

    proc, payload = _run_cli(
        "--registry",
        str(registry),
        *cli_args,
        cwd=outside,
    )

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]
    assert "home directory" in payload["error"]


def test_sync_installed_expands_tilde_for_codex_home_and_plan_file(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    fake_home = tmp_path / "fake-home"
    codex_dir = fake_home / ".codex-fixture"
    codex_dir.mkdir(parents=True)
    registry = tmp_path / "registry.json"
    snapshot_file = fake_home / "pre-update.json"

    env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}

    proc_preview, payload_preview = _run_cli(
        "--registry",
        str(registry),
        "automation-prompts",
        "sync-installed",
        "--codex-home",
        "~/.codex-fixture",
        cwd=outside,
        env=env,
    )
    assert proc_preview.returncode == 0
    assert payload_preview == {"ok": True, "status": "not_installed", "entries": []}

    snapshot_file.write_text(json.dumps(payload_preview), encoding="utf-8")
    proc_execute, payload_execute = _run_cli(
        "--registry",
        str(registry),
        "automation-prompts",
        "sync-installed",
        "--execute",
        "--codex-home",
        "~/.codex-fixture",
        "--plan-file",
        "~/pre-update.json",
        cwd=outside,
        env=env,
    )
    assert proc_execute.returncode == 0
    assert payload_execute == {"ok": True, "status": "not_installed", "results": []}
    assert list(outside.iterdir()) == []


def test_automation_prompts_rejects_broken_and_file_parent_ancestors_allows_valid_symlink_parent(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    broken_link = tmp_path / "broken-parent"
    broken_link.symlink_to(tmp_path / "missing-target")
    regular_file = tmp_path / "regular-parent"
    regular_file.write_text("file\n", encoding="utf-8")
    valid_target = tmp_path / "valid-target"
    valid_target.mkdir()
    valid_link = tmp_path / "valid-parent"
    valid_link.symlink_to(valid_target)

    for parent, fragment in ((broken_link, "broken symbolic link"), (regular_file, "regular file")):
        proc_home, payload_home = _run_cli(
            "--registry",
            str(registry),
            "automation-prompts",
            "sync-installed",
            "--codex-home",
            str(parent / "new-home"),
            cwd=outside,
        )
        assert proc_home.returncode == 1
        assert payload_home["ok"] is False
        assert "--codex-home" in payload_home["error"]
        assert fragment in payload_home["error"]

        proc_plan, payload_plan = _run_cli(
            "--registry",
            str(registry),
            "automation-prompts",
            "plan",
            "--codex-home",
            str(valid_target),
            "--plan-file",
            str(parent / "plan.json"),
            cwd=outside,
        )
        assert proc_plan.returncode == 1
        assert payload_plan["ok"] is False
        assert "--plan-file" in payload_plan["error"]
        assert fragment in payload_plan["error"]

    proc_ok, payload_ok = _run_cli(
        "--registry",
        str(registry),
        "automation-prompts",
        "sync-installed",
        "--codex-home",
        str(valid_link / "new-home"),
        cwd=outside,
    )
    assert proc_ok.returncode == 0
    assert payload_ok == {"ok": True, "status": "not_installed", "entries": []}
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("rel_path", ["missing/../broken", "missing/../broken/child"])
def test_automation_prompts_rejects_broken_link_via_missing_dotdot(
    tmp_path: Path,
    rel_path: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    absent = outside / "absent"
    (outside / "broken").symlink_to(absent)

    proc, payload = _run_cli(
        "--registry",
        str(registry),
        "automation-prompts",
        "sync-installed",
        "--codex-home",
        rel_path,
        cwd=outside,
    )
    assert proc.returncode == 1
    assert payload["ok"] is False
    assert "--codex-home" in payload["error"]
    assert "broken symbolic link" in payload["error"]
    assert not absent.exists()

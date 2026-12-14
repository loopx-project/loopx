from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("HOMEDRIVE", None)
    env.pop("HOMEPATH", None)
    env["CODEX_HOME"] = str(home / "codex-fallback")
    env["CLAUDE_HOME"] = str(home / "claude-fallback")
    env["OPENCODE_CONFIG_DIR"] = str(home / "opencode-fallback")
    env["GEMINI_HOME"] = str(home / "gemini-fallback")
    env["CURSOR_HOME"] = str(home / "cursor-fallback")
    env["ZCODE_HOME"] = str(home / "zcode-fallback")
    env["AGY_HOME"] = str(home / "agy-fallback")
    env["PI_CODING_AGENT_DIR"] = str(home / "pi-agent")
    env.pop("LOOPX_REGISTRY", None)
    return env


def _run_cli(
    args: list[str],
    *,
    tmp_path: Path,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    run_cwd = cwd or (tmp_path / "cwd")
    run_cwd.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=run_cwd,
        env=_isolated_env(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("surface", "flag"),
    [
        ("codex", "--codex-home"),
        ("claude-code", "--claude-home"),
        ("opencode", "--opencode-home"),
        ("gemini", "--gemini-home"),
        ("cursor", "--cursor-home"),
        ("zcode", "--zcode-home"),
        ("antigravity-app", "--agy-home"),
    ],
)
@pytest.mark.parametrize("blank_value", ["", "   "])
@pytest.mark.parametrize(
    ("mode_flags", "expected_operation", "expected_execute"),
    [
        (["--dry-run"], "install", False),
        (["--install"], "install", True),
        (["--uninstall"], "uninstall", True),
    ],
)
def test_slash_commands_rejects_blank_home_flags_without_fallback_writes(
    tmp_path: Path,
    surface: str,
    flag: str,
    blank_value: str,
    mode_flags: list[str],
    expected_operation: str,
    expected_execute: bool,
) -> None:
    cwd = tmp_path / "cwd"
    proc = _run_cli(
        [
            "--format",
            "json",
            "slash-commands",
            *mode_flags,
            "--surface",
            surface,
            flag,
            blank_value,
        ],
        tmp_path=tmp_path,
        cwd=cwd,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_slash_command_install_v0"
    assert payload["operation"] == expected_operation
    assert payload["execute"] is expected_execute
    assert payload["failure_phase"] == "preflight_validation"
    assert payload["partial_write_possible"] is False
    assert payload["effective_surfaces"] == []
    assert flag in payload["reason"]
    assert list((tmp_path / "home").iterdir()) == []
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("target_kind", ["file", "file_ancestor", "broken_symlink"])
@pytest.mark.parametrize("mode_flags", [["--install"], ["--dry-run"], ["--uninstall"]])
def test_slash_commands_rejects_non_directory_and_broken_symlink_home_targets(
    tmp_path: Path,
    target_kind: str,
    mode_flags: list[str],
) -> None:
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("file", encoding="utf-8")
    if target_kind == "file":
        target = regular_file
    elif target_kind == "file_ancestor":
        target = regular_file / "nested-home"
    else:
        target = tmp_path / "dangling-home"
        target.symlink_to(tmp_path / "missing-target")

    proc = _run_cli(
        [
            "--format",
            "json",
            "slash-commands",
            *mode_flags,
            "--surface",
            "codex",
            "--codex-home",
            str(target),
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_slash_command_install_v0"
    assert "--codex-home" in payload["reason"]


@pytest.mark.parametrize("blank_value", ["", "   "])
def test_slash_commands_rejects_blank_cli_bin_in_catalog_and_install_modes(
    tmp_path: Path,
    blank_value: str,
) -> None:
    catalog_proc = _run_cli(
        ["--format", "json", "slash-commands", "--cli-bin", blank_value],
        tmp_path=tmp_path,
    )
    assert catalog_proc.returncode == 1
    assert "Traceback" not in catalog_proc.stderr
    catalog_payload = json.loads(catalog_proc.stdout)
    assert catalog_payload["ok"] is False
    assert catalog_payload["schema_version"] == "loopx_slash_command_catalog_v0"
    assert "--cli-bin" in catalog_payload["reason"]

    install_proc = _run_cli(
        [
            "--format",
            "json",
            "slash-commands",
            "--dry-run",
            "--surface",
            "codex",
            "--cli-bin",
            blank_value,
        ],
        tmp_path=tmp_path,
    )
    assert install_proc.returncode == 1
    assert "Traceback" not in install_proc.stderr
    install_payload = json.loads(install_proc.stdout)
    assert install_payload["ok"] is False
    assert install_payload["schema_version"] == "loopx_slash_command_install_v0"
    assert "--cli-bin" in install_payload["reason"]

    top_level_proc = _run_cli(
        [
            "--format",
            "json",
            "--cli-bin",
            blank_value,
            "slash-commands",
            "--dry-run",
            "--surface",
            "codex",
        ],
        tmp_path=tmp_path,
    )
    assert top_level_proc.returncode == 2
    assert "--cli-bin" in top_level_proc.stderr


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--goal-id", "   "),
        ("--agent-id", "   "),
        ("--conversation-id", "   "),
        ("--pi-project", "   "),
    ],
)
def test_slash_commands_rejects_blank_binding_and_pi_project_flags(
    tmp_path: Path,
    flag: str,
    value: str,
) -> None:
    proc = _run_cli(
        [
            "--format",
            "json",
            "slash-commands",
            "--dry-run",
            "--surface",
            "antigravity-app",
            flag,
            value,
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_slash_command_install_v0"
    assert flag in payload["reason"]


def test_slash_commands_rejects_blank_or_file_runtime_root_and_blank_registry(
    tmp_path: Path,
) -> None:
    regular_file = tmp_path / "runtime-file"
    regular_file.write_text("x", encoding="utf-8")

    for extra_global in (
        ["--runtime-root", "   "],
        ["--runtime-root", str(regular_file)],
        ["--registry", "   "],
    ):
        proc = _run_cli(
            [
                "--format",
                "json",
                *extra_global,
                "slash-commands",
                "--dry-run",
                "--surface",
                "antigravity-app",
                "--with-agy-hooks",
                "--goal-id",
                "goal-1",
            ],
            tmp_path=tmp_path,
        )
        assert proc.returncode == 1
        assert "Traceback" not in proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert payload["schema_version"] == "loopx_slash_command_install_v0"
        assert extra_global[0] in payload["reason"]


@pytest.mark.parametrize("bad_kind", ["blank", "file", "broken_symlink"])
def test_slash_commands_inspect_pi_rejects_invalid_pi_project(
    tmp_path: Path,
    bad_kind: str,
) -> None:
    if bad_kind == "blank":
        target = "   "
    elif bad_kind == "file":
        file_path = tmp_path / "pi-not-dir"
        file_path.write_text("file", encoding="utf-8")
        target = str(file_path)
    else:
        link_path = tmp_path / "pi-dangling"
        link_path.symlink_to(tmp_path / "missing-pi-dir")
        target = str(link_path)

    proc = _run_cli(
        [
            "--format",
            "json",
            "slash-commands",
            "--inspect",
            "--surface",
            "pi",
            "--pi-project",
            target,
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_pi_installation_readback_v0"
    assert payload["location"] == "invalid"
    assert "--pi-project" in payload["reason"]


def test_slash_commands_markdown_errors_render_cleanly_across_modes(
    tmp_path: Path,
) -> None:
    install_md = _run_cli(
        [
            "--format",
            "markdown",
            "slash-commands",
            "--dry-run",
            "--surface",
            "codex",
            "--codex-home",
            "   ",
        ],
        tmp_path=tmp_path,
    )
    assert install_md.returncode == 1
    assert "Traceback" not in install_md.stderr
    assert "# LoopX Slash Command Install" in install_md.stdout
    assert "--codex-home" in install_md.stdout

    catalog_md = _run_cli(
        ["--format", "markdown", "slash-commands", "--cli-bin", "   "],
        tmp_path=tmp_path,
    )
    assert catalog_md.returncode == 1
    assert "# LoopX Slash Commands" in catalog_md.stdout
    assert "--cli-bin" in catalog_md.stdout

    inspect_md = _run_cli(
        [
            "--format",
            "markdown",
            "slash-commands",
            "--inspect",
            "--surface",
            "pi",
            "--pi-project",
            "   ",
        ],
        tmp_path=tmp_path,
    )
    assert inspect_md.returncode == 1
    assert "# Pi installation readback" in inspect_md.stdout
    assert "--pi-project" in inspect_md.stdout


def test_slash_commands_valid_install_uninstall_and_inspect_roundtrip(
    tmp_path: Path,
) -> None:
    codex_home = tmp_path / "valid-codex"
    install_proc = _run_cli(
        [
            "--format",
            "json",
            "slash-commands",
            "--install",
            "--surface",
            "codex",
            "--codex-home",
            str(codex_home),
        ],
        tmp_path=tmp_path,
    )
    assert install_proc.returncode == 0, install_proc.stderr
    assert json.loads(install_proc.stdout)["ok"] is True
    assert (codex_home / "skills" / "loopx" / "SKILL.md").is_file()

    uninstall_proc = _run_cli(
        [
            "--format",
            "json",
            "slash-commands",
            "--uninstall",
            "--surface",
            "codex",
            "--codex-home",
            str(codex_home),
        ],
        tmp_path=tmp_path,
    )
    assert uninstall_proc.returncode == 0, uninstall_proc.stderr
    assert json.loads(uninstall_proc.stdout)["ok"] is True

    project_dir = tmp_path / "pi-proj"
    project_dir.mkdir()
    inspect_proc = _run_cli(
        [
            "--format",
            "json",
            "slash-commands",
            "--inspect",
            "--surface",
            "pi",
            "--pi-project",
            str(project_dir),
        ],
        tmp_path=tmp_path,
    )
    assert inspect_proc.returncode == 0, inspect_proc.stderr
    inspect_payload = json.loads(inspect_proc.stdout)
    assert inspect_payload["ok"] is True
    assert inspect_payload["location"] == "absent"


def test_slash_commands_expands_tilde_home_into_isolated_home(
    tmp_path: Path,
) -> None:
    inherited_profile = os.environ.get("USERPROFILE")
    expanded_proc = _run_cli(
        [
            "--format",
            "json",
            "slash-commands",
            "--install",
            "--surface",
            "codex",
            "--codex-home",
            "~/tilde-codex",
        ],
        tmp_path=tmp_path,
    )
    assert expanded_proc.returncode == 0, expanded_proc.stderr
    assert json.loads(expanded_proc.stdout)["ok"] is True
    assert (tmp_path / "home" / "tilde-codex" / "skills" / "loopx" / "SKILL.md").is_file()
    if inherited_profile and Path(inherited_profile) != (tmp_path / "home"):
        assert not (Path(inherited_profile) / "tilde-codex").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user account lookup raises RuntimeError")
def test_slash_commands_rejects_unresolvable_tilde_user_home_on_posix(
    tmp_path: Path,
) -> None:
    missing_home = "~loopx-missing-account/path"
    for cli_args, expected_schema, expected_flag in (
        (
            [
                "--format",
                "json",
                "slash-commands",
                "--dry-run",
                "--surface",
                "codex",
                "--codex-home",
                missing_home,
            ],
            "loopx_slash_command_install_v0",
            "--codex-home",
        ),
        (
            [
                "--format",
                "json",
                "slash-commands",
                "--inspect",
                "--surface",
                "pi",
                "--pi-project",
                missing_home,
            ],
            "loopx_pi_installation_readback_v0",
            "--pi-project",
        ),
        (
            [
                "--format",
                "json",
                "--runtime-root",
                missing_home,
                "slash-commands",
                "--dry-run",
                "--surface",
                "antigravity-app",
                "--with-agy-hooks",
                "--goal-id",
                "goal-1",
            ],
            "loopx_slash_command_install_v0",
            "--runtime-root",
        ),
        (
            [
                "--format",
                "json",
                "slash-commands",
                "--dry-run",
                "--surface",
                "pi",
                "--pi-project",
                missing_home,
            ],
            "loopx_slash_command_install_v0",
            "--pi-project",
        ),
    ):
        proc = _run_cli(cli_args, tmp_path=tmp_path)
        assert proc.returncode == 1, proc.stderr
        assert "Traceback" not in proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert payload["schema_version"] == expected_schema
        assert expected_flag in payload["reason"]


def test_slash_commands_dual_host_preflight_rejection_vs_partial_execution_failure(
    tmp_path: Path,
) -> None:
    # 1) Preflight rejection on second host prevents any writes to the first host.
    preflight_codex = tmp_path / "preflight-codex"
    preflight_codex.mkdir()
    preflight_proc = _run_cli(
        [
            "--format",
            "json",
            "slash-commands",
            "--install",
            "--surface",
            "codex",
            "--surface",
            "claude-code",
            "--codex-home",
            str(preflight_codex),
            "--claude-home",
            "",
        ],
        tmp_path=tmp_path,
    )
    assert preflight_proc.returncode == 1, preflight_proc.stderr
    assert "Traceback" not in preflight_proc.stderr
    preflight_payload = json.loads(preflight_proc.stdout)
    assert preflight_payload["ok"] is False
    assert preflight_payload["schema_version"] == "loopx_slash_command_install_v0"
    assert preflight_payload["failure_phase"] == "preflight_validation"
    assert preflight_payload["partial_write_possible"] is False
    assert preflight_payload["requested_surfaces"] == ["codex", "claude-code"]
    assert preflight_payload["effective_surfaces"] == []
    assert "--claude-home" in preflight_payload["reason"]
    assert list(preflight_codex.iterdir()) == []
    assert list((tmp_path / "home").iterdir()) == []

    # 2) Mid-execution failure on second host preserves resolved effective_surfaces
    #    and flags partial_write_possible=True so callers know first host may be written.
    codex_dir = tmp_path / "host-a"
    claude_dir = tmp_path / "host-b"
    codex_dir.mkdir()
    claude_dir.mkdir()
    conflict_file = claude_dir / "skills"
    conflict_sentinel = "user-owned-conflict-file\n"
    conflict_file.write_text(conflict_sentinel, encoding="utf-8")

    partial_proc = _run_cli(
        [
            "--format",
            "json",
            "slash-commands",
            "--install",
            "--surface",
            "codex",
            "--surface",
            "claude-code",
            "--codex-home",
            str(codex_dir),
            "--claude-home",
            str(claude_dir),
        ],
        tmp_path=tmp_path,
    )
    assert partial_proc.returncode == 1, partial_proc.stderr
    assert "Traceback" not in partial_proc.stderr
    partial_payload = json.loads(partial_proc.stdout)
    assert partial_payload["ok"] is False
    assert partial_payload["schema_version"] == "loopx_slash_command_install_v0"
    assert partial_payload["operation"] == "install"
    assert partial_payload["execute"] is True
    assert partial_payload["failure_phase"] == "execution"
    assert partial_payload["partial_write_possible"] is True
    assert partial_payload["requested_surfaces"] == ["codex", "claude-code"]
    assert partial_payload["effective_surfaces"] == ["codex", "claude-code"]
    assert (codex_dir / "skills" / "loopx" / "SKILL.md").is_file()
    assert conflict_file.is_file()
    assert conflict_file.read_text(encoding="utf-8") == conflict_sentinel

    # Markdown output also surfaces failure_phase, partial_write_possible, and surfaces.
    partial_md = _run_cli(
        [
            "--format",
            "markdown",
            "slash-commands",
            "--install",
            "--surface",
            "codex",
            "--surface",
            "claude-code",
            "--codex-home",
            str(codex_dir),
            "--claude-home",
            str(claude_dir),
        ],
        tmp_path=tmp_path,
    )
    assert partial_md.returncode == 1, partial_md.stderr
    assert "Traceback" not in partial_md.stderr
    assert "- failure_phase: `execution`" in partial_md.stdout
    assert "- partial_write_possible: `True`" in partial_md.stdout
    assert "- surfaces: `codex,claude-code`" in partial_md.stdout

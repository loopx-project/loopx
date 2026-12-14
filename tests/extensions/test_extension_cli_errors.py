from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_extension_error(
    completed: subprocess.CompletedProcess[str],
    *,
    expected_substring: str | None = None,
) -> dict[str, object]:
    assert completed.returncode == 2, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert isinstance(payload, dict)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_extension_error_v0"
    assert payload["status"] == "invalid_request"
    assert isinstance(payload["error"], str) and payload["error"]
    if expected_substring is not None:
        assert expected_substring in payload["error"]
    return payload


def test_extension_init_skips_broken_registry_and_rejects_blank_destination(
    tmp_path: Path,
) -> None:
    malformed = tmp_path / "broken.json"
    malformed.write_text("{not json", encoding="utf-8")
    target = tmp_path / "demo-starter"

    for bad_registry in (malformed, tmp_path):
        completed = _run_cli(
            [
                "--registry",
                str(bad_registry),
                "extension",
                "init",
                "demo-ext",
                "--destination",
                str(target),
            ],
            cwd=tmp_path,
        )
        assert completed.returncode == 0, completed.stderr
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is True
        assert payload["operation"] == "init"
        assert payload["extension_id"] == "demo-ext"

    for blank_destination in ("", "   "):
        rejected = _run_cli(
            [
                "--registry",
                str(malformed),
                "extension",
                "init",
                "demo-ext",
                "--destination",
                blank_destination,
            ],
            cwd=tmp_path,
        )
        _assert_extension_error(rejected, expected_substring="--destination")


def test_extension_list_returns_structured_error_on_malformed_or_directory_registry(
    tmp_path: Path,
) -> None:
    malformed = tmp_path / "broken.json"
    malformed.write_text("{not json", encoding="utf-8")

    for bad_registry in (malformed, tmp_path):
        completed = _run_cli(
            ["--registry", str(bad_registry), "extension", "list"],
            cwd=tmp_path,
        )
        _assert_extension_error(completed)


def test_extension_explicit_runtime_root_and_state_file_skip_broken_registry(
    tmp_path: Path,
) -> None:
    malformed = tmp_path / "broken.json"
    malformed.write_text("{not json", encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    explicit_state = tmp_path / "custom" / "state.json"

    by_runtime = _run_cli(
        [
            "--registry",
            str(malformed),
            "--runtime-root",
            str(runtime_root),
            "extension",
            "list",
        ],
        cwd=tmp_path,
    )
    assert by_runtime.returncode == 0, by_runtime.stderr
    assert json.loads(by_runtime.stdout)["ok"] is True

    by_state = _run_cli(
        [
            "--registry",
            str(malformed),
            "extension",
            "list",
            "--state-file",
            str(explicit_state),
        ],
        cwd=tmp_path,
    )
    assert by_state.returncode == 0, by_state.stderr
    assert json.loads(by_state.stdout)["ok"] is True


def test_extension_relative_runtime_root_anchors_to_registry_project_root_from_external_cwd(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("{not json", encoding="utf-8")
    external_cwd = tmp_path / "elsewhere"
    external_cwd.mkdir()

    installed = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            ".loopx-runtime",
            "extension",
            "install",
            "--bundled",
            "loopx-lark",
            "--execute",
        ],
        cwd=external_cwd,
    )
    assert installed.returncode == 0, installed.stderr
    assert (project / ".loopx-runtime" / "extensions" / "state.json").is_file()
    assert not (external_cwd / ".loopx-runtime").exists()

    listed = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            ".loopx-runtime",
            "extension",
            "list",
        ],
        cwd=external_cwd,
    )
    assert listed.returncode == 0, listed.stderr
    payload = json.loads(listed.stdout)
    assert payload["ok"] is True
    assert [item["id"] for item in payload["extensions"]] == ["loopx-lark"]


def test_extension_registry_common_runtime_root_anchors_from_external_cwd(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps({"common_runtime_root": ".project-runtime", "goals": []}),
        encoding="utf-8",
    )
    external_cwd = tmp_path / "elsewhere"
    external_cwd.mkdir()

    installed = _run_cli(
        [
            "--registry",
            str(registry),
            "extension",
            "install",
            "--bundled",
            "loopx-lark",
            "--execute",
        ],
        cwd=external_cwd,
    )
    assert installed.returncode == 0, installed.stderr
    assert (project / ".project-runtime" / "extensions" / "state.json").is_file()
    assert not (external_cwd / ".project-runtime").exists()

    listed = _run_cli(
        ["--registry", str(registry), "extension", "list"],
        cwd=external_cwd,
    )
    assert listed.returncode == 0, listed.stderr
    payload = json.loads(listed.stdout)
    assert payload["ok"] is True
    assert [item["id"] for item in payload["extensions"]] == ["loopx-lark"]


@pytest.mark.parametrize(
    ("cli_args", "expected_substring"),
    [
        (["extension", "list", "--state-file", ""], "--state-file"),
        (["extension", "list", "--state-file", "   "], "--state-file"),
        (["--runtime-root", "", "extension", "list"], "--runtime-root"),
        (["--runtime-root", "   ", "extension", "list"], "--runtime-root"),
        (["extension", "install", "--manifest", ""], "--manifest"),
        (["extension", "upgrade", "--manifest", "   "], "--manifest"),
        (["extension", "doctor", "   "], "extension_id"),
        (["extension", "doctor", "", "--all-enabled"], "exactly one extension_id"),
    ],
)
def test_extension_cli_rejects_blank_and_ambiguous_inputs_fail_closed(
    tmp_path: Path,
    cli_args: list[str],
    expected_substring: str,
) -> None:
    runtime_root = tmp_path / "runtime"
    prefix = [] if "--runtime-root" in cli_args else ["--runtime-root", str(runtime_root)]
    completed = _run_cli([*prefix, *cli_args], cwd=tmp_path)
    _assert_extension_error(completed, expected_substring=expected_substring)


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home lookup raises RuntimeError")
def test_extension_cli_handles_home_expansion_and_missing_user_fail_closed(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")
    registry_bytes_before = registry.read_bytes()
    env = {**os.environ, "HOME": str(fake_home)}

    listed_ok = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "~/runtime",
            "extension",
            "list",
        ],
        cwd=tmp_path,
        env=env,
    )
    assert listed_ok.returncode == 0, listed_ok.stderr
    assert json.loads(listed_ok.stdout)["ok"] is True

    bad_cases = [
        (["--registry", str(registry), "--runtime-root", "~loopx-missing-account/rt", "extension", "list"], "--runtime-root"),
        (["--registry", str(registry), "--runtime-root", "~/runtime", "extension", "list", "--state-file", "~loopx-missing-account/state.json"], "--state-file"),
        (["--registry", str(registry), "--runtime-root", "~/runtime", "extension", "install", "--manifest", "~loopx-missing-account/ext.json"], "--manifest"),
        (["--registry", str(registry), "extension", "init", "demo-ext", "--destination", "~loopx-missing-account/ext"], "--destination"),
    ]
    for cli_args, expected in bad_cases:
        completed = _run_cli(cli_args, cwd=tmp_path, env=env)
        _assert_extension_error(completed, expected_substring=expected)
    assert registry.read_bytes() == registry_bytes_before

    bad_registry = tmp_path / "bad_common_root_registry.json"
    bad_registry.write_text(
        json.dumps({"common_runtime_root": "~loopx-missing-account/rt", "goals": []}),
        encoding="utf-8",
    )
    bad_common = _run_cli(
        ["--registry", str(bad_registry), "extension", "list"],
        cwd=tmp_path,
        env=env,
    )
    _assert_extension_error(bad_common, expected_substring="common_runtime_root")

    # Dangling parent symlink and regular-file parent ancestor fail closed, while valid symlink parent works.
    broken_link = tmp_path / "broken-parent"
    broken_link.symlink_to(tmp_path / "missing-target")
    regular_file = tmp_path / "not-a-dir.txt"
    regular_file.write_text("x", encoding="utf-8")

    for cli_args, expected in (
        (["--registry", str(registry), "--runtime-root", str(broken_link / "rt"), "extension", "list"], "--runtime-root"),
        (["--registry", str(registry), "--runtime-root", str(regular_file / "rt"), "extension", "list"], "--runtime-root"),
        (["--registry", str(registry), "extension", "list", "--state-file", str(broken_link / "state.json")], "--state-file"),
        (["--registry", str(registry), "extension", "init", "demo-ext", "--destination", str(broken_link / "ext")], "--destination"),
    ):
        completed = _run_cli(cli_args, cwd=tmp_path, env=env)
        _assert_extension_error(completed, expected_substring=expected)

    valid_parent = tmp_path / "valid-parent"
    valid_parent.symlink_to(fake_home)
    via_link = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(valid_parent / "runtime"),
            "extension",
            "list",
        ],
        cwd=tmp_path,
        env=env,
    )
    assert via_link.returncode == 0, via_link.stderr
    assert json.loads(via_link.stdout)["ok"] is True

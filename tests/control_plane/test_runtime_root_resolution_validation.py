from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.paths import (
    configured_runtime_route,
    effective_runtime_root,
    resolve_runtime_root,
)


@pytest.mark.parametrize("bad_override", [" ", "   ", "\t\n"])
def test_resolve_runtime_root_rejects_whitespace_override(
    tmp_path: Path,
    bad_override: str,
) -> None:
    with pytest.raises(ValueError, match="runtime_root must not be whitespace-only"):
        resolve_runtime_root({}, bad_override, registry_path=tmp_path / "registry.json")


@pytest.mark.parametrize("bad_declared", [" ", "   ", "\t", 123, ["a"], {"path": "x"}])
def test_resolve_runtime_root_rejects_whitespace_and_non_string_common_runtime_root(
    tmp_path: Path,
    bad_declared: object,
) -> None:
    with pytest.raises(ValueError, match="common_runtime_root"):
        resolve_runtime_root(
            {"common_runtime_root": bad_declared},
            None,
            registry_path=tmp_path / "registry.json",
        )


def test_effective_runtime_root_explicit_override_skips_broken_registry_and_anchors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("{not json", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    assert effective_runtime_root(registry, ".runtime") == project / ".runtime"
    assert effective_runtime_root(registry, str(tmp_path / "abs")) == tmp_path / "abs"
    with pytest.raises(ValueError, match="runtime_root must not be whitespace-only"):
        effective_runtime_root(registry, "   ")


def test_configured_runtime_route_marks_whitespace_runtime_root_invalid(
    tmp_path: Path,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"common_runtime_root": "   ", "goals": []}),
        encoding="utf-8",
    )
    route = configured_runtime_route(registry_path=registry)
    assert route["status"] == "invalid"
    assert "common_runtime_root" in str(route["recommended_action"])

    override_route = configured_runtime_route(
        registry_path=tmp_path / "missing.json",
        runtime_root_override="   ",
    )
    assert override_route["status"] == "invalid"
    assert "runtime_root" in str(override_route["recommended_action"])


@pytest.mark.parametrize(
    "subcommand_args",
    [
        ["automation-cadence", "--goal-id", "g1"],
        ["spend-ceiling", "--goal-id", "g1"],
        ["configuration-backup", "export", "--output", "out.json"],
    ],
)
def test_cli_commands_reject_whitespace_runtime_root_fail_closed(
    tmp_path: Path,
    subcommand_args: list[str],
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"goals": [{"id": "g1", "domain": "engineering", "status": "active"}]}),
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            "   ",
            *subcommand_args,
        ],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert "whitespace-only" in payload["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home lookup raises RuntimeError")
def test_runtime_root_resolution_translates_missing_user_home_expansion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    assert resolve_runtime_root({}, "~/runtime") == fake_home / "runtime"
    with pytest.raises(ValueError, match="runtime_root could not expand home directory"):
        resolve_runtime_root({}, "~loopx-missing-account/runtime")
    with pytest.raises(ValueError, match="common_runtime_root could not expand home directory"):
        resolve_runtime_root({"common_runtime_root": "~loopx-missing-account/runtime"}, None)
    with pytest.raises(ValueError, match="runtime_root could not expand home directory"):
        effective_runtime_root(tmp_path / "registry.json", "~loopx-missing-account/runtime")

    route = configured_runtime_route(
        registry_path=tmp_path / "missing.json",
        runtime_root_override="~loopx-missing-account/runtime",
    )
    assert route["status"] == "invalid"
    assert "runtime_root" in str(route["recommended_action"])

    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"goals": [{"id": "g1", "domain": "engineering", "status": "active"}]}),
        encoding="utf-8",
    )
    registry_bytes_before = registry.read_bytes()
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            "~loopx-missing-account/runtime",
            "automation-cadence",
            "--goal-id",
            "g1",
        ],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert "runtime_root" in payload["error"]
    assert registry.read_bytes() == registry_bytes_before

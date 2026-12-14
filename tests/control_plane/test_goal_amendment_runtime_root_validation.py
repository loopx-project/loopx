"""Regression tests for goal-amendment-proposal runtime-root anchoring and CLI validation."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.cli_commands.goal_amendment_proposal import admit_goal_amendment_proposal
from loopx.control_plane.goals.goal_amendment_runtime import (
    _anchor_explicit_runtime_root,
    _configured_source_runtime_root,
)
from tests.control_plane.test_goal_amendment_proposal import (
    GOAL_ID,
    _proposal,
    _write_fixture,
)


def _run_cli(
    *argv: str,
    cwd: Path,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "--format",
            "json",
            *argv,
        ],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        timeout=60,
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
    )
    payload = json.loads(result.stdout) if result.stdout.strip() else {}
    return result, payload


def _make_relative_runtime_fixture(
    tmp_path: Path,
    *,
    relative_runtime: str = ".loopx-runtime",
) -> dict[str, Path]:
    paths = _write_fixture(tmp_path)
    project = paths["project"]
    target_runtime = project / relative_runtime
    paths["runtime"].rename(target_runtime)

    registry_payload = json.loads(paths["registry"].read_text(encoding="utf-8"))
    registry_payload["common_runtime_root"] = relative_runtime
    paths["registry"].write_text(
        json.dumps(registry_payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    paths["runtime"] = target_runtime
    return paths


def test_cli_submit_and_list_anchor_relative_common_runtime_root_off_cwd(
    tmp_path: Path,
) -> None:
    paths = _make_relative_runtime_fixture(tmp_path, relative_runtime=".loopx-runtime")
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()

    proposal_json = tmp_path / "proposal.json"
    proposal_json.write_text(json.dumps(_proposal(paths)), encoding="utf-8")

    submit_proc, submit_payload = _run_cli(
        "--registry",
        str(paths["registry"]),
        "goal-amendment-proposal",
        "--proposal-json",
        str(proposal_json),
        cwd=other_cwd,
    )
    assert submit_proc.returncode == 0, submit_proc.stderr or submit_proc.stdout
    assert submit_proc.stderr == ""
    assert submit_payload["ok"] is True
    assert submit_payload["admission"] == "admitted"
    assert (paths["runtime"] / "goals" / GOAL_ID / "amendment-proposals" / "journal.jsonl").is_file()
    assert not (other_cwd / ".loopx-runtime").exists()

    list_proc, list_payload = _run_cli(
        "--registry",
        str(paths["registry"]),
        "goal-amendment-proposal",
        "--list",
        "--goal-id",
        GOAL_ID,
        cwd=other_cwd,
    )
    assert list_proc.returncode == 0, list_proc.stderr or list_proc.stdout
    assert list_proc.stderr == ""
    assert list_payload["ok"] is True
    assert list_payload["count"] == 1
    assert list_payload["rows"][0]["proposal_id"] == submit_payload["proposal_id"]
    assert not (other_cwd / ".loopx-runtime").exists()


def test_cli_relative_runtime_root_override_anchors_to_registry_project_root_off_cwd(
    tmp_path: Path,
) -> None:
    paths = _make_relative_runtime_fixture(tmp_path, relative_runtime=".custom-rt")
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()

    # Point registry common_runtime_root elsewhere so only explicit --runtime-root works.
    registry_payload = json.loads(paths["registry"].read_text(encoding="utf-8"))
    registry_payload["common_runtime_root"] = ".unused-rt"
    paths["registry"].write_text(
        json.dumps(registry_payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    proposal_json = tmp_path / "proposal.json"
    proposal_json.write_text(json.dumps(_proposal(paths)), encoding="utf-8")

    submit_proc, submit_payload = _run_cli(
        "--registry",
        str(paths["registry"]),
        "--runtime-root",
        ".custom-rt",
        "goal-amendment-proposal",
        "--proposal-json",
        str(proposal_json),
        cwd=other_cwd,
    )
    assert submit_proc.returncode == 0, submit_proc.stderr or submit_proc.stdout
    assert submit_payload["ok"] is True
    assert not (other_cwd / ".custom-rt").exists()
    assert not (paths["project"] / ".unused-rt").exists()

    list_proc, list_payload = _run_cli(
        "--registry",
        str(paths["registry"]),
        "--runtime-root",
        ".custom-rt",
        "goal-amendment-proposal",
        "--list",
        "--goal-id",
        GOAL_ID,
        cwd=other_cwd,
    )
    assert list_proc.returncode == 0, list_proc.stderr or list_proc.stdout
    assert list_payload["ok"] is True
    assert list_payload["count"] == 1
    assert list_payload["rows"][0]["proposal_id"] == submit_payload["proposal_id"]
    assert not (other_cwd / ".custom-rt").exists()


def test_admit_goal_amendment_proposal_anchors_relative_common_runtime_root_off_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _make_relative_runtime_fixture(tmp_path, relative_runtime=".api-rt")
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    proposal = _proposal(paths)
    monkeypatch.chdir(other_cwd)

    record = admit_goal_amendment_proposal(
        proposal=proposal,
        project=paths["project"],
        registry_path=paths["registry"],
    )
    assert record["admission"] == "admitted"
    assert (paths["runtime"] / "goals" / GOAL_ID / "amendment-proposals" / "journal.jsonl").is_file()
    assert not (other_cwd / ".api-rt").exists()


@pytest.mark.parametrize(
    ("extra_top", "sub_argv", "expected_fragment"),
    [
        (["--runtime-root", ""], ["goal-amendment-proposal", "--list", "--goal-id", GOAL_ID], "--runtime-root must not be blank"),
        (["--runtime-root", "   "], ["goal-amendment-proposal", "--list", "--goal-id", GOAL_ID], "--runtime-root must not be blank"),
        ([], ["goal-amendment-proposal", "--list", "--goal-id", ""], "--list requires --goal-id"),
        ([], ["goal-amendment-proposal", "--list", "--goal-id", "   "], "--list requires --goal-id"),
        ([], ["goal-amendment-proposal", "--list", "--goal-id", GOAL_ID, "--project", ""], "--project must not be blank"),
        ([], ["goal-amendment-proposal", "--list", "--goal-id", GOAL_ID, "--project", "   "], "--project must not be blank"),
        ([], ["goal-amendment-proposal", "--proposal-json", ""], "--proposal-json must not be blank"),
        ([], ["goal-amendment-proposal", "--proposal-json", "   "], "--proposal-json must not be blank"),
        ([], ["goal-amendment-proposal", "--governed", ""], "--governed must not be blank"),
        ([], ["goal-amendment-proposal", "--governed", "   "], "--governed must not be blank"),
        ([], ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID, "--goal-instance-id", "   "], "--governed requires --goal-id and --goal-instance-id"),
        ([], ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID, "--goal-instance-id", "inst-1", "--request-json", "   "], "--request-json must not be blank"),
        ([], ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID, "--goal-instance-id", "inst-1", "--operation-id", "   "], "--operation-id must not be blank"),
        ([], ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID, "--goal-instance-id", "inst-1", "--agent-id", "   "], "--agent-id must not be blank"),
    ],
)
def test_cli_rejects_blank_flags_fail_closed(
    tmp_path: Path,
    extra_top: list[str],
    sub_argv: list[str],
    expected_fragment: str,
) -> None:
    paths = _write_fixture(tmp_path)
    proc, payload = _run_cli(
        "--registry",
        str(paths["registry"]),
        *extra_top,
        *sub_argv,
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]


def test_cli_submit_rejects_empty_explicit_goal_id(tmp_path: Path) -> None:
    paths = _write_fixture(tmp_path)
    proposal_json = tmp_path / "proposal.json"
    proposal_json.write_text(json.dumps(_proposal(paths)), encoding="utf-8")

    proc, payload = _run_cli(
        "--registry",
        str(paths["registry"]),
        "goal-amendment-proposal",
        "--proposal-json",
        str(proposal_json),
        "--goal-id",
        "",
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    assert payload["ok"] is False


@pytest.mark.parametrize("bad_runtime_root", ["   ", "", 123, ["bad"]])
def test_cli_rejects_invalid_registry_common_runtime_root(
    tmp_path: Path,
    bad_runtime_root: Any,
) -> None:
    paths = _write_fixture(tmp_path)
    registry_payload = json.loads(paths["registry"].read_text(encoding="utf-8"))
    registry_payload["common_runtime_root"] = bad_runtime_root
    paths["registry"].write_text(json.dumps(registry_payload), encoding="utf-8")

    proc, payload = _run_cli(
        "--registry",
        str(paths["registry"]),
        "goal-amendment-proposal",
        "--list",
        "--goal-id",
        GOAL_ID,
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    assert payload["ok"] is False
    assert "common_runtime_root" in payload["error"]


def test_goal_amendment_runtime_anchors_relative_roots_to_registry_project_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "proj"
    registry_path = project / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    other_cwd = tmp_path / "other"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    expected = (project / ".loopx-rt").resolve()
    assert (
        _configured_source_runtime_root(
            {"common_runtime_root": ".loopx-rt"},
            registry_path=registry_path,
        )
        == expected
    )
    assert (
        _anchor_explicit_runtime_root(
            Path(".loopx-rt"),
            registry_path=registry_path,
        )
        == expected
    )
    for bad in (None, "", "   ", 42):
        with pytest.raises(ValueError, match="configured runtime root"):
            _configured_source_runtime_root(
                {"common_runtime_root": bad},
                registry_path=registry_path,
            )

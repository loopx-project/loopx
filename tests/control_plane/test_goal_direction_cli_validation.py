"""Regression tests for goal-direction CLI validation and relative runtime-root anchoring."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.cli import main as cli_main
from loopx.control_plane.goals.direction_runtime import execute_goal_direction
from loopx.control_plane.projects.registry_codec import (
    source_session_registry_transaction,
)


def _run_cli_subprocess(
    argv: list[str], *, cwd: Path
) -> tuple[int, dict[str, Any], str]:
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *argv],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    assert "Traceback" not in proc.stderr, proc.stderr
    assert "Traceback" not in proc.stdout, proc.stdout
    payload = json.loads(proc.stdout)
    return proc.returncode, payload, proc.stderr


def _create_relative_direction_fixture(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], *, runtime_rel: str = ".loopx-runtime"
) -> dict[str, Any]:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    runtime = project / runtime_rel
    assert (
        cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "project",
                "register",
                "--project-id",
                "direction-rel-project",
                "--project-kind",
                "work",
                "--knowledge-root",
                str(project),
                "--goal-id",
                "direction-rel-goal",
                "--objective",
                "Verify relative direction runtime root anchoring",
                "--non-goal",
                "No remote changes",
                "--acceptance",
                "Independent validation passes",
                "--next-effect",
                "Inspect the direction contract",
                "--stop-condition",
                "Stop when inactive",
                "--goal-instance-profile",
                "source_session_v1",
                "--operation-id",
                "create-direction-rel-goal",
                "--registered-agent",
                "agent-a",
                "--canonical-storage",
                "file",
            ]
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    goal_ref = created["goal_ref"]

    # Rewrite common_runtime_root to project-relative path.
    with source_session_registry_transaction(registry, operation="test") as tx:
        payload_copy = tx.payload_copy()
        payload_copy["common_runtime_root"] = runtime_rel
        tx.commit(payload_copy)

    return {
        "project": project,
        "registry": registry,
        "runtime": runtime,
        "runtime_rel": runtime_rel,
        "goal_id": goal_ref["goal_id"],
        "goal_instance_id": goal_ref["goal_instance_id"],
    }


def _assert_unavailable_envelope(payload: dict[str, Any], *forbidden_substrings: str) -> None:
    assert payload["ok"] is False
    assert payload["status"] == "unavailable"
    assert payload["execution_authority_granted"] is False
    assert payload["acceptance_assessed"] is False
    rendered = json.dumps(payload, ensure_ascii=False)
    for secret in forbidden_substrings:
        assert secret not in rendered


def test_foreign_cwd_relative_common_runtime_root_inspect_and_api(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = _create_relative_direction_fixture(tmp_path, capsys)
    foreign = tmp_path / "foreign-cwd"
    foreign.mkdir()

    # 1) CLI inspect from foreign CWD anchors relative common_runtime_root.
    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(fixture["registry"]),
            "goal-direction",
            "--operation",
            "inspect",
            "--goal-id",
            fixture["goal_id"],
            "--goal-instance-id",
            fixture["goal_instance_id"],
        ],
        cwd=foreign,
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert payload["goal_ref"]["goal_id"] == fixture["goal_id"]
    assert not (foreign / fixture["runtime_rel"]).exists()

    # 2) Matching relative --runtime-root override from foreign CWD succeeds.
    rc_match, payload_match, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(fixture["registry"]),
            "--runtime-root",
            fixture["runtime_rel"],
            "goal-direction",
            "--operation",
            "inspect",
            "--goal-id",
            fixture["goal_id"],
            "--goal-instance-id",
            fixture["goal_instance_id"],
        ],
        cwd=foreign,
    )
    assert rc_match == 0, payload_match
    assert payload_match["ok"] is True
    assert not (foreign / fixture["runtime_rel"]).exists()

    # 3) Direct Python runtime API from foreign CWD also anchors cleanly.
    monkeypatch.chdir(foreign)
    api_result = execute_goal_direction(
        registry_path=fixture["registry"],
        goal_id=fixture["goal_id"],
        goal_instance_id=fixture["goal_instance_id"],
        operation="inspect",
    )
    assert api_result["ok"] is True
    assert not (foreign / fixture["runtime_rel"]).exists()


@pytest.mark.parametrize("override_kind", ["relative_mismatch", "absolute_mismatch"])
def test_mismatched_runtime_root_override_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], override_kind: str
) -> None:
    fixture = _create_relative_direction_fixture(tmp_path, capsys)
    foreign = tmp_path / "foreign-mismatch"
    foreign.mkdir()
    override = (
        ".other-runtime"
        if override_kind == "relative_mismatch"
        else str(tmp_path / "other-runtime")
    )

    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(fixture["registry"]),
            "--runtime-root",
            override,
            "goal-direction",
            "--operation",
            "inspect",
            "--goal-id",
            fixture["goal_id"],
            "--goal-instance-id",
            fixture["goal_instance_id"],
        ],
        cwd=foreign,
    )
    assert rc == 1
    _assert_unavailable_envelope(payload, str(tmp_path))

    with pytest.raises(ValueError, match="does not match source Goal routing"):
        execute_goal_direction(
            registry_path=fixture["registry"],
            goal_id=fixture["goal_id"],
            goal_instance_id=fixture["goal_instance_id"],
            operation="inspect",
            runtime_root=Path(override),
        )


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--runtime-root", ""),
        ("--runtime-root", "   "),
        ("--request-json", ""),
        ("--request-json", "   "),
        ("--agent-id", ""),
        ("--agent-id", "   "),
        ("--operation", ""),
        ("--operation", "   "),
        ("--goal-id", ""),
        ("--goal-id", "   "),
        ("--goal-instance-id", ""),
        ("--goal-instance-id", "   "),
    ],
)
def test_blank_cli_flags_fail_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], flag: str, value: str
) -> None:
    fixture = _create_relative_direction_fixture(tmp_path, capsys)
    argv = ["--format", "json", "--registry", str(fixture["registry"])]
    if flag == "--runtime-root":
        argv += [
            "--runtime-root",
            value,
            "goal-direction",
            "--operation",
            "inspect",
            "--goal-id",
            fixture["goal_id"],
            "--goal-instance-id",
            fixture["goal_instance_id"],
        ]
    else:
        cmd_flags = {
            "--operation": "inspect",
            "--goal-id": fixture["goal_id"],
            "--goal-instance-id": fixture["goal_instance_id"],
        }
        cmd_flags[flag] = value
        argv.append("goal-direction")
        for key, item in cmd_flags.items():
            argv.extend([key, item])

    rc, payload, _ = _run_cli_subprocess(argv, cwd=fixture["project"])
    assert rc == 1
    _assert_unavailable_envelope(payload, str(tmp_path))


@pytest.mark.parametrize("bad_common_runtime_root", ["", "   ", 12345])
def test_invalid_common_runtime_root_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], bad_common_runtime_root: Any
) -> None:
    fixture = _create_relative_direction_fixture(tmp_path, capsys)
    with source_session_registry_transaction(fixture["registry"], operation="test") as tx:
        payload_copy = tx.payload_copy()
        payload_copy["common_runtime_root"] = bad_common_runtime_root
        tx.commit(payload_copy)

    with pytest.raises(ValueError, match="registered runtime root"):
        execute_goal_direction(
            registry_path=fixture["registry"],
            goal_id=fixture["goal_id"],
            goal_instance_id=fixture["goal_instance_id"],
            operation="inspect",
        )

    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(fixture["registry"]),
            "goal-direction",
            "--operation",
            "inspect",
            "--goal-id",
            fixture["goal_id"],
            "--goal-instance-id",
            fixture["goal_instance_id"],
        ],
        cwd=tmp_path,
    )
    assert rc == 1
    _assert_unavailable_envelope(payload, str(tmp_path))


@pytest.mark.parametrize("kind", ["malformed_registry", "directory_registry", "malformed_request_json", "array_request_json"])
def test_unreadable_inputs_return_sanitized_unavailable_envelope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    fixture = _create_relative_direction_fixture(tmp_path, capsys)
    registry_arg = fixture["registry"]
    extra: list[str] = []
    if kind == "malformed_registry":
        registry_arg = tmp_path / "broken-registry.json"
        registry_arg.write_text("{not json", encoding="utf-8")
    elif kind == "directory_registry":
        registry_arg = tmp_path / "dir-registry"
        registry_arg.mkdir()
    elif kind == "malformed_request_json":
        req = tmp_path / "broken-request.json"
        req.write_text("{not json", encoding="utf-8")
        extra = ["--request-json", str(req)]
    else:
        req = tmp_path / "array-request.json"
        req.write_text("[1, 2, 3]", encoding="utf-8")
        extra = ["--request-json", str(req)]

    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(registry_arg),
            "goal-direction",
            "--operation",
            "inspect",
            "--goal-id",
            fixture["goal_id"],
            "--goal-instance-id",
            fixture["goal_instance_id"],
            *extra,
        ],
        cwd=tmp_path,
    )
    assert rc == 1
    _assert_unavailable_envelope(payload, str(tmp_path))


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--request-json", "~loopx-missing-account/request.json"),
        ("--runtime-root", "~loopx-missing-account/runtime"),
    ],
)
def test_unknown_tilde_user_paths_return_sanitized_unavailable_envelope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], flag: str, value: str
) -> None:
    fixture = _create_relative_direction_fixture(tmp_path, capsys)
    argv = ["--format", "json", "--registry", str(fixture["registry"])]
    if flag == "--runtime-root":
        argv += [
            "--runtime-root",
            value,
            "goal-direction",
            "--operation",
            "inspect",
            "--goal-id",
            fixture["goal_id"],
            "--goal-instance-id",
            fixture["goal_instance_id"],
        ]
    else:
        argv += [
            "goal-direction",
            "--operation",
            "inspect",
            "--goal-id",
            fixture["goal_id"],
            "--goal-instance-id",
            fixture["goal_instance_id"],
            "--request-json",
            value,
        ]
    rc, payload, _ = _run_cli_subprocess(argv, cwd=tmp_path)
    assert rc == 1
    _assert_unavailable_envelope(payload, "~loopx-missing-account", str(tmp_path))

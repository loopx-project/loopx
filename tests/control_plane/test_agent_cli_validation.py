from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.cli_commands.agent_capabilities import handle_agent_capabilities
from loopx.cli_commands.agent_context import handle_agent_context
from loopx.cli_commands.agent_directory import handle_agent_directory
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
)
from loopx.control_plane.projects.registry_codec import ProjectRegistryError

REPO_ROOT = Path(__file__).parents[2]


def _write_agent_registry(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(parents=True, exist_ok=True)
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_project_registry_v0",
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "goal-alpha",
                        "project": str(project),
                        "repo": str(project),
                        "status": "active",
                        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
                        "spawn_policy": {
                            "mode": "multi_subagent",
                            "spawn_allowed": True,
                            "max_children": 2,
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry_path, runtime_root


def _run_cli(
    registry_path: Path,
    runtime_root: Path,
    argv: list[str],
    *,
    cwd: Path,
) -> tuple[int, dict[str, Any], str]:
    env = dict(os.environ)
    env["LOOPX_USAGE_PING"] = "0"
    existing_pp = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        f"{REPO_ROOT}{os.pathsep}{existing_pp}" if existing_pp else str(REPO_ROOT)
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            *argv,
        ],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert "Traceback" not in completed.stderr
    assert "Traceback" not in completed.stdout
    return completed.returncode, json.loads(completed.stdout), completed.stderr


# --- agent-directory ---


@pytest.mark.parametrize(
    ("extra_argv", "expected_fragment"),
    [
        (["--goal-id", ""], "--goal-id must not be blank"),
        (["--goal-id", "   "], "--goal-id must not be blank"),
        (["--goal-id", "goal-alpha", "--agent-id", ""], "--agent-id must not be blank"),
        (["--goal-id", "goal-alpha", "--agent-id", "   "], "--agent-id must not be blank"),
        (["--goal-id", "goal-alpha", "--cursor", ""], "--cursor must not be blank"),
        (["--goal-id", "goal-alpha", "--cursor", "   "], "--cursor must not be blank"),
    ],
)
def test_agent_directory_cli_rejects_blank_flags_without_bypass(
    tmp_path: Path,
    extra_argv: list[str],
    expected_fragment: str,
) -> None:
    registry_path, runtime_root = _write_agent_registry(tmp_path)
    rc, payload, _ = _run_cli(
        registry_path,
        runtime_root,
        ["agent-directory", *extra_argv],
        cwd=tmp_path,
    )

    assert rc == 1
    assert payload["ok"] is False
    assert payload["schema_version"] == "peer_agent_directory_v0"
    assert payload["error_code"] == "agent_directory_collection_failed"
    assert expected_fragment in payload["reason"]


def test_agent_directory_handler_catches_registry_error_as_structured_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, Any]] = []

    def fail_registry(*_args: object, **_kwargs: object) -> object:
        raise ProjectRegistryError("corrupt registry envelope")

    monkeypatch.setattr(
        "loopx.cli_commands.agent_directory.load_goal_from_registry",
        fail_registry,
    )
    args = argparse.Namespace(
        goal_id="goal-alpha",
        agent_id=None,
        cursor=None,
        runtime_root=None,
    )
    rc = handle_agent_directory(
        args,
        tmp_path / "registry.json",
        tmp_path / "runtime",
        lambda payload, _fmt, _renderer: captured.append(payload),
        lambda _args: "json",
    )

    assert rc == 1
    assert captured[0]["ok"] is False
    assert captured[0]["error_code"] == "agent_directory_collection_failed"
    assert "corrupt registry envelope" in captured[0]["reason"]


# --- agent-capabilities ---


@pytest.mark.parametrize(
    ("argv", "expected_fragment"),
    [
        (["agent-capabilities", "--goal-id", "", "--agent-id", "agent-a"], "--goal-id must not be blank"),
        (["agent-capabilities", "--goal-id", "   ", "--agent-id", "agent-a"], "--goal-id must not be blank"),
        (["agent-capabilities", "--goal-id", "goal-alpha", "--agent-id", ""], "--agent-id must not be blank"),
        (["agent-capabilities", "--goal-id", "goal-alpha", "--agent-id", "   "], "--agent-id must not be blank"),
        (
            ["agent-capabilities", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--available-capability", ""],
            "--available-capability must not be blank",
        ),
        (
            ["agent-capabilities", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--available-capability", "   "],
            "--available-capability must not be blank",
        ),
        (
            ["agent-capabilities", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--unavailable-capability", "   "],
            "--unavailable-capability must not be blank",
        ),
        (
            ["agent-capabilities", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--forget-capability", "   "],
            "--forget-capability must not be blank",
        ),
    ],
)
def test_agent_capabilities_cli_rejects_blank_flags(
    tmp_path: Path,
    argv: list[str],
    expected_fragment: str,
) -> None:
    registry_path, runtime_root = _write_agent_registry(tmp_path)
    rc, payload, _ = _run_cli(registry_path, runtime_root, argv, cwd=tmp_path)

    assert rc == 1
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]


def test_agent_capabilities_handler_catches_authority_and_registry_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for exc in (
        ProjectRegistryError("registry unreadable"),
        LocalCoordinationAuthorityUnavailable(
            "sqlite locked",
            code="authority_unavailable",
            payload={},
        ),
    ):
        captured: list[dict[str, Any]] = []

        def fail_memory(*_args: object, _exc: Exception = exc, **_kwargs: object) -> object:
            raise _exc

        monkeypatch.setattr(
            "loopx.cli_commands.agent_capabilities.agent_capability_memory",
            fail_memory,
        )
        args = argparse.Namespace(
            goal_id="goal-alpha",
            agent_id="agent-a",
            available=None,
            unavailable=None,
            forget=None,
            execute=False,
        )
        rc = handle_agent_capabilities(
            args,
            tmp_path / "registry.json",
            tmp_path / "runtime",
            lambda payload, _fmt, _renderer: captured.append(payload),
            lambda _args: "json",
        )
        assert rc == 1
        assert captured[0]["ok"] is False
        assert str(exc) in captured[0]["error"]


# --- agent-context ---


@pytest.mark.parametrize(
    ("argv", "expected_fragment"),
    [
        (["agent-context", "--goal-id", "", "--agent-id", "agent-a", "--phase", "before_plan"], "--goal-id must not be blank"),
        (["agent-context", "--goal-id", "   ", "--agent-id", "agent-a", "--phase", "before_plan"], "--goal-id must not be blank"),
        (["agent-context", "--goal-id", "goal-alpha", "--agent-id", "", "--phase", "before_plan"], "--agent-id must not be blank"),
        (["agent-context", "--goal-id", "goal-alpha", "--agent-id", "   ", "--phase", "before_plan"], "--agent-id must not be blank"),
        (
            ["agent-context", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--phase", "before_plan", "--goal-instance-id", ""],
            "--goal-instance-id must not be blank",
        ),
        (
            ["agent-context", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--phase", "before_plan", "--goal-instance-id", "   "],
            "--goal-instance-id must not be blank",
        ),
        (
            ["agent-context", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--phase", "after_delegate_result", "--turn-instance-id", ""],
            "--turn-instance-id must not be blank",
        ),
        (
            ["agent-context", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--phase", "after_delegate_result", "--turn-instance-id", "   "],
            "--turn-instance-id must not be blank",
        ),
        (
            ["agent-context", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--phase", "before_plan", "--capability-gap-ref", ""],
            "--capability-gap-ref must not be blank",
        ),
        (
            ["agent-context", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--phase", "before_plan", "--capability-gap-ref", "   "],
            "--capability-gap-ref must not be blank",
        ),
        (
            ["agent-context", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--phase", "before_plan", "--capability-candidate-json", '"hello"'],
            "capability candidate must be a JSON object",
        ),
        (
            ["agent-context", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--phase", "before_plan", "--capability-candidate-json", "123"],
            "capability candidate must be a JSON object",
        ),
        (
            ["agent-context", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--phase", "before_plan", "--capability-candidate-json", "[]"],
            "capability candidate must be a JSON object",
        ),
        (
            ["agent-context", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--phase", "before_plan", "--capability-candidate-json", "null"],
            "capability candidate must be a JSON object",
        ),
        (
            ["agent-context", "--goal-id", "goal-alpha", "--agent-id", "agent-a", "--phase", "before_plan", "--capability-candidate-json", "not-json"],
            "capability candidate must be JSON",
        ),
    ],
)
def test_agent_context_cli_rejects_blank_flags_and_non_object_candidates(
    tmp_path: Path,
    argv: list[str],
    expected_fragment: str,
) -> None:
    registry_path, runtime_root = _write_agent_registry(tmp_path)
    rc, payload, _ = _run_cli(registry_path, runtime_root, argv, cwd=tmp_path)

    assert rc == 1
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]


def test_agent_context_cli_accepts_valid_inputs(tmp_path: Path) -> None:
    registry_path, runtime_root = _write_agent_registry(tmp_path)
    rc, payload, _ = _run_cli(
        registry_path,
        runtime_root,
        [
            "agent-context",
            "--goal-id",
            "goal-alpha",
            "--agent-id",
            "agent-a",
            "--phase",
            "before_plan",
            "--capability-gap-ref",
            "gap-001",
            "--capability-candidate-json",
            '{"owner":"loopx","candidate":"read_only"}',
        ],
        cwd=tmp_path,
    )

    assert rc == 0
    assert payload["ok"] is True
    assert payload["read_only"] is True


def test_agent_context_handler_catches_projection_errors_as_structured_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path, runtime_root = _write_agent_registry(tmp_path)
    captured: list[dict[str, Any]] = []

    def fail_project(*_args: object, **_kwargs: object) -> object:
        raise LocalCoordinationAuthorityUnavailable(
            "authority unavailable",
            code="authority_unavailable",
            payload={},
        )

    monkeypatch.setattr(
        "loopx.cli_commands.agent_context.project_goal_agent_context",
        fail_project,
    )
    args = argparse.Namespace(
        goal_id="goal-alpha",
        agent_id="agent-a",
        phase="before_plan",
        native_child_operation=None,
        native_child_outcome=None,
        native_child_count=None,
        turn_instance_id=None,
        goal_instance_id=None,
        capability_gap_ref=None,
        capability_candidate_json=[],
        capability_planning_trigger=None,
    )
    rc = handle_agent_context(
        args,
        registry_path,
        runtime_root,
        lambda payload, _fmt, _renderer: captured.append(payload),
        lambda _args: "json",
    )

    assert rc == 1
    assert captured[0]["ok"] is False
    assert "authority unavailable" in captured[0]["error"]

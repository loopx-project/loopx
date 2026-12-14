"""Regression tests for relative common_runtime_root anchoring in todo/handoff CLI commands."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.todos import add_goal_todo, complete_goal_todo
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _cli_env() -> dict[str, str]:
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing}" if existing else str(REPO_ROOT)
    env["LOOPX_USAGE_PING"] = "0"
    return env


def _run_cli_from_cwd(
    cwd: Path,
    registry: Path,
    *argv: str,
) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--registry", str(registry), "--format", "json", *argv],
        cwd=cwd,
        env=_cli_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.stdout.strip(), f"empty stdout (rc={proc.returncode}): {proc.stderr}"
    return proc.returncode, json.loads(proc.stdout)


def _setup_relative_runtime_project(
    tmp_path: Path,
    *,
    provider: str,
) -> tuple[Path, Path, Path, Path, Path]:
    project = tmp_path / "project"
    loopx_dir = project / ".loopx"
    loopx_dir.mkdir(parents=True)
    runtime = project / ".loopx-runtime"
    state = project / "ACTIVE_GOAL_STATE.md"
    state.write_text(
        "---\nstatus: active\nupdated_at: 2026-08-01T00:00:00Z\n---\n\n## Agent Todo\n",
        encoding="utf-8",
    )
    registry = loopx_dir / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": ".loopx-runtime",
                "goals": [
                    {
                        "id": "goal-rel",
                        "domain": "engineering",
                        "status": "active",
                        "repo": str(project),
                        "state_file": state.name,
                        "adapter": {"kind": "generic_project_goal_v0", "status": "connected"},
                        "coordination": {
                            "agent_model": "peer_v1",
                            "registered_agents": ["agent-a", "agent-b"],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    projection = build_todo_runtime_shadow_projection(
        goal_id="goal-rel",
        handoff_mode="soft_claim",
        todos=[],
    )
    initialize_canonical_authority(
        runtime,
        "goal-rel",
        projection,
        state_path=state,
        provider=provider,
    )
    foreign_cwd = tmp_path / "elsewhere"
    foreign_cwd.mkdir()
    return project, registry, runtime, state, foreign_cwd


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_todo_and_handoff_cli_commands_anchor_relative_runtime_root_from_foreign_cwd(
    tmp_path: Path,
    provider: str,
) -> None:
    project, registry, runtime, state, foreign_cwd = _setup_relative_runtime_project(
        tmp_path, provider=provider
    )

    op_id = f"todo-create-rel-{provider}"
    created = add_goal_todo(
        registry_path=registry,
        goal_id="goal-rel",
        role="agent",
        text="[P1] Preserve relative runtime root anchoring across foreign working directories.",
        claimed_by="agent-a",
        agent_id="agent-a",
        operation_id=op_id,
    )
    todo_id = str(created["todo_id"])
    assert created["ok"] is True

    # 1. `todo receipt` from foreign CWD resolves the project's relative runtime root.
    code, receipt = _run_cli_from_cwd(
        foreign_cwd,
        registry,
        "todo",
        "receipt",
        "--goal-id",
        "goal-rel",
        "--operation-id",
        op_id,
    )
    assert code == 0 and receipt["ok"] is True and receipt["status"] == "found", receipt

    # 2. `todo project-markdown` dry-run from foreign CWD resolves the project's relative runtime root.
    code, projected = _run_cli_from_cwd(
        foreign_cwd,
        registry,
        "todo",
        "project-markdown",
        "--goal-id",
        "goal-rel",
        "--provider-revision",
        str(created["provider_revision"]),
    )
    assert code == 0 and projected["ok"] is True, projected

    # 3. `handoff inspect` + `prepare` from foreign CWD resolves the project's relative runtime root.
    code, inspected = _run_cli_from_cwd(
        foreign_cwd,
        registry,
        "handoff",
        "inspect",
        "--goal-id",
        "goal-rel",
        "--todo-id",
        todo_id,
        "--agent-id",
        "agent-a",
        "--session-id",
        "session-a",
        "--workspace",
        str(project),
    )
    assert code == 0 and inspected["ok"] is True and inspected["note_state"] == "missing", inspected

    code, prepared = _run_cli_from_cwd(
        foreign_cwd,
        registry,
        "handoff",
        "prepare",
        "--goal-id",
        "goal-rel",
        "--todo-id",
        todo_id,
        "--agent-id",
        "agent-a",
        "--session-id",
        "session-a",
        "--workspace",
        str(project),
        "--operation-id",
        f"handoff-prepare-{provider}",
        "--expected-revision",
        str(inspected["provider_revision"]),
        "--rationale",
        "Verify relative runtime root anchoring during handoff.",
        "--source-ref",
        "artifact:relative-root-test",
    )
    assert code == 0 and prepared["ok"] is True, prepared

    # 4. `todo result-read` from foreign CWD reads the completion result stored under project runtime root.
    code, before_acc = _run_cli_from_cwd(
        foreign_cwd,
        registry,
        "goal-acceptance",
        "inspect",
        "--goal-id",
        "goal-rel",
    )
    assert code == 0, before_acc
    acceptance_doc = tmp_path / "acceptance.json"
    result_body = "# Result\n\nVerified relative runtime root.\n"
    acceptance_doc.write_text(
        json.dumps(
            {
                "scope": {"kind": "all_advancement"},
                "objective": "Verify relative runtime root completion result readback",
                "non_goals": [],
                "criteria": [
                    {
                        "id": "result",
                        "description": "Accepted result file exists",
                        "validation_argv": [sys.executable, "-c", "pass"],
                        "validation_timeout_seconds": 5,
                    }
                ],
                "bindings": [{"todo_id": todo_id, "criterion_ids": ["result"]}],
            }
        ),
        encoding="utf-8",
    )
    code, configured = _run_cli_from_cwd(
        foreign_cwd,
        registry,
        "goal-acceptance",
        "configure",
        "--goal-id",
        "goal-rel",
        "--document",
        str(acceptance_doc),
        "--expected-provider-revision",
        str(before_acc["provider_revision"]),
        "--execute",
    )
    assert code == 0, configured

    result_file = tmp_path / "result.md"
    result_file.write_text(result_body, encoding="utf-8")
    completed = complete_goal_todo(
        registry_path=registry,
        goal_id="goal-rel",
        todo_id=todo_id,
        role="agent",
        agent_id="agent-a",
        evidence="verified",
        completion_result_file=result_file,
        no_followup=True,
    )
    assert completed["ok"] is True, completed

    code, readback = _run_cli_from_cwd(
        foreign_cwd,
        registry,
        "todo",
        "result-read",
        "--goal-id",
        "goal-rel",
        "--todo-id",
        todo_id,
    )
    assert code == 0 and readback["ok"] is True, readback
    assert readback.get("text") == result_body

    # Confirm no spurious runtime directory was created under the foreign working directory.
    assert not (foreign_cwd / ".loopx-runtime").exists()
    assert runtime.exists() and state.exists()

"""Lease owner identity must fold the same Python whitespace as Todo claim."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

from canonical_authority_fixture import initialize_canonical_authority

from loopx.cli import main as cli_main
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)

NEL_OWNER = "Agent\u0085A"
SEPARATOR_OWNER = "Agent\u001cA"


def _invoke(cli_args: list[str]) -> tuple[int, dict[str, object]]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            code = cli_main(cli_args)
            returncode = 0 if code is None else int(code)
    except SystemExit as exc:
        returncode = exc.code if isinstance(exc.code, int) else 1
    payload = json.loads(stdout_buf.getvalue() or "{}")
    if not isinstance(payload, dict):
        raise AssertionError(stdout_buf.getvalue() + stderr_buf.getvalue())
    return returncode, payload


def _seed_goal(tmp_path: Path, *, registered_agents: list[str], claimed_by: str | None):
    runtime, state, registry = tmp_path / "runtime", tmp_path / "state.md", tmp_path / "registry.json"
    goal, target = "lease-agent-identity", "todo_identity"
    state.write_text("# Synthetic lease identity\n\n## Agent Todo\n")
    registry.write_text(json.dumps({
        "common_runtime_root": str(runtime),
        "goals": [{
            "id": goal,
            "repo": str(tmp_path),
            "state_file": state.name,
            "coordination": {"registered_agents": registered_agents},
        }],
    }))
    todo = {
        "schema_version": "todo_item_v0",
        "todo_id": target,
        "role": "agent",
        "status": "open",
        "done": False,
        "text": "Acquire with a Python-whitespace owner spelling",
        "archive_state": "active",
        "source_section": "Agent Todo",
        "index": 1,
        "task_class": "advancement_task",
    }
    if claimed_by is not None:
        todo["claimed_by"] = claimed_by
    projection = build_todo_runtime_shadow_projection(
        goal_id=goal, handoff_mode="hard_lease", leases=[], todos=[todo],
    )
    initialize_canonical_authority(runtime, goal, projection, state_path=state, provider="file")
    return runtime, registry, goal, target


def _cli(registry: Path, runtime: Path, *args: str) -> tuple[int, dict[str, object]]:
    return _invoke([
        "--registry", str(registry),
        "--runtime-root", str(runtime),
        "--format", "json",
        *args,
    ])


def test_claim_and_lease_acquire_accept_the_same_python_whitespace_owner(tmp_path):
    runtime, registry, goal, target = _seed_goal(
        tmp_path, registered_agents=["agent-a"], claimed_by=None,
    )

    claim_code, claimed = _cli(
        registry, runtime,
        "todo", "claim", "--goal-id", goal, "--todo-id", target,
        "--claimed-by", NEL_OWNER, "--agent-id", NEL_OWNER,
    )
    assert claim_code == 0, claimed
    assert claimed["ok"] is True
    assert claimed["claimed_by"] == "agent-a"

    inspect_code, inspected = _cli(
        registry, runtime, "task-lease", "inspect", "--goal-id", goal, "--todo-id", target,
    )
    assert inspect_code == 0, inspected
    lease = inspected["lease"]
    assert isinstance(lease, dict)
    release_code, released = _cli(
        registry, runtime,
        "task-lease", "release", "--goal-id", goal, "--todo-id", target,
        "--owner", "agent-a",
        "--idempotency-key", str(lease["idempotency_key"]),
        "--expected-version", str(lease["version"]),
    )
    assert release_code == 0, released

    acquire_code, acquired = _cli(
        registry, runtime,
        "task-lease", "acquire", "--goal-id", goal, "--todo-id", target,
        "--owner", NEL_OWNER,
        "--idempotency-key", "nel-acquire",
        "--expected-version", str(released["lease"]["version"]),
        "--ttl-seconds", "600",
    )
    assert acquire_code == 0, acquired
    assert acquired["ok"] is True
    assert acquired["lease"]["owner"] == "agent-a"


def test_lease_acquire_accepts_separator_whitespace_owner_and_registry_alias(tmp_path):
    runtime, registry, goal, target = _seed_goal(
        tmp_path, registered_agents=[SEPARATOR_OWNER], claimed_by="agent-a",
    )

    acquire_code, acquired = _cli(
        registry, runtime,
        "task-lease", "acquire", "--goal-id", goal, "--todo-id", target,
        "--owner", SEPARATOR_OWNER,
        "--idempotency-key", "separator-acquire",
        "--expected-version", "0",
        "--ttl-seconds", "600",
    )
    assert acquire_code == 0, acquired
    assert acquired["ok"] is True
    assert acquired["lease"]["owner"] == "agent-a"

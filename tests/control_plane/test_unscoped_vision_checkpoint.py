from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def _run_cli(
    registry: Path, runtime_root: Path, cwd: Path, *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            *args,
        ],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )


def test_unscoped_goal_refresh_does_not_trap_in_missing_vision_checkpoint(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir(parents=True)
    registry = project / ".loopx" / "registry.json"
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(parents=True)
    goal_id = "unscoped-vision-goal"

    boot = _run_cli(
        registry,
        runtime_root,
        project,
        "bootstrap",
        "--project",
        str(project),
        "--goal-id",
        goal_id,
        "--objective",
        "Verify unscoped goal refresh does not require per-agent vision",
        "--no-global-sync",
    )
    assert boot.returncode == 0, boot.stderr or boot.stdout

    todo_add = _run_cli(
        registry,
        runtime_root,
        project,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--priority",
        "P1",
        "--text",
        "Deliver one bounded unscoped segment.",
    )
    assert todo_add.returncode == 0, todo_add.stderr or todo_add.stdout

    refresh = _run_cli(
        registry,
        runtime_root,
        project,
        "refresh-state",
        "--goal-id",
        goal_id,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--recommended-action",
        "Continue the next bounded segment.",
        "--no-global-sync",
        "--suppress-external-sinks",
    )
    assert refresh.returncode == 0, refresh.stderr or refresh.stdout
    refresh_payload = json.loads(refresh.stdout)
    checkpoint = refresh_payload["vision_checkpoint"]
    assert checkpoint["agent_id"] is None
    assert checkpoint["required"] is False
    assert checkpoint["satisfied"] is True
    assert checkpoint["decision"] == "not_required"
    assert "missing_baseline" not in checkpoint

    guard = _run_cli(
        registry,
        runtime_root,
        project,
        "quota",
        "should-run",
        "--goal-id",
        goal_id,
        "--context-delivery",
        "off",
    )
    assert guard.returncode == 0, guard.stderr or guard.stdout
    guard_payload = json.loads(guard.stdout)
    gaps = guard_payload.get("goal_frontier_projection", {}).get("acceptance_gaps", [])
    assert not any(gap.get("kind") == "vision_checkpoint_missing" for gap in gaps), gaps
    audit = guard_payload.get("vision_continuation_audit") or {}
    audit_gaps = audit.get("acceptance_gaps") or []
    assert not any(gap.get("kind") == "vision_checkpoint_missing" for gap in audit_gaps), audit

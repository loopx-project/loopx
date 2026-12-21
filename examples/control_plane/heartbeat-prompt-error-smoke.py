#!/usr/bin/env python3
"""Smoke-test heartbeat-prompt failure rendering."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
GOAL_ID = "heartbeat-error-goal"
AGENT_ID = "codex-side-bypass"
SCOPE = "scope without identity"
INVALID_SCOPE = "invalid <scope>"


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )


def assert_failure_payload(payload: dict) -> None:
    assert set(payload) == {"schema_version", "ok", "goal_id", "error"}, payload
    assert payload["schema_version"] == "heartbeat_agent_input_v1", payload
    assert payload["ok"] is False, payload
    assert payload["goal_id"] == GOAL_ID, payload
    assert "--agent-scope requires --agent-id" in payload["error"], payload


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="heartbeat-error-") as tmp:
        return check_errors(Path(tmp).resolve())


def check_errors(root: Path) -> int:
    active_state = root / "ACTIVE_GOAL_STATE.md"
    registry = root / "registry.json"
    active_state.write_text("# Active State\n", encoding="utf-8")
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": GOAL_ID,
                        "coordination": {
                            "registered_agents": [AGENT_ID],
                            "agent_model": "peer_v1",
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    markdown_result = run_cli(
        "heartbeat-prompt",
        "--goal-id",
        GOAL_ID,
        "--active-state",
        str(active_state),
        "--agent-scope",
        SCOPE,
    )
    assert markdown_result.returncode == 1, markdown_result.stdout
    markdown = markdown_result.stdout
    assert "# Heartbeat Automation Prompt Error" in markdown, markdown
    assert "No heartbeat task body was generated." in markdown, markdown
    assert "--agent-scope requires --agent-id" in markdown, markdown
    assert "Copy this task body into a Codex App heartbeat automation." not in markdown, markdown
    assert "````text\n\n````" not in markdown, markdown
    assert f"- goal_id: `{GOAL_ID}`" in markdown, markdown
    assert f"- active_state = resolved_active_state: `{active_state}`" in markdown, markdown
    assert "- active_state_source: `explicit`" in markdown, markdown
    assert f"- agent_scopes: `['{SCOPE}']`" in markdown, markdown
    assert "- thin: `True`" in markdown, markdown
    assert "- full:" not in markdown, markdown

    json_result = run_cli(
        "--format",
        "json",
        "heartbeat-prompt",
        "--goal-id",
        GOAL_ID,
        "--active-state",
        str(active_state),
        "--agent-scope",
        SCOPE,
    )
    assert json_result.returncode == 1, json_result.stdout
    assert_failure_payload(json.loads(json_result.stdout))

    invalid_scope_result = run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "heartbeat-prompt",
        "--goal-id",
        GOAL_ID,
        "--active-state",
        str(active_state),
        "--agent-id",
        AGENT_ID,
        "--agent-scope",
        INVALID_SCOPE,
    )
    assert invalid_scope_result.returncode == 1, invalid_scope_result.stdout
    invalid_scope_payload = json.loads(invalid_scope_result.stdout)
    assert "agent scope must be compact text without angle brackets" in invalid_scope_payload["error"], (
        invalid_scope_payload
    )
    assert invalid_scope_payload["agent_id"] == AGENT_ID, invalid_scope_payload
    assert "agent_scopes" not in invalid_scope_payload, invalid_scope_payload

    print("heartbeat-prompt-error-smoke ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.agent_registry import require_registered_agent_id
from loopx.cli import main
from loopx.control_plane.agents.supervisor_events import (
    record_supervisor_proposal,
    supervisor_event_log_path,
)


def _write_registry(
    tmp_path: Path,
    *,
    goals: list[dict[str, object]],
    common_runtime_root: str = ".loopx/runtime",
) -> Path:
    project_root = tmp_path / "project"
    registry_path = project_root / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "common_runtime_root": common_runtime_root,
                "goals": goals,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return registry_path


def _write_state_file(tmp_path: Path, goal_id: str) -> Path:
    state_file = tmp_path / "project" / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        f"---\nstatus: active\nowner_mode: goal\nobjective: test {goal_id}\n---\n\n# Active Goal State\n\n## Next Action\n\n- [P1] Inspect peer status.\n",
        encoding="utf-8",
    )
    return state_file


@pytest.mark.parametrize("bad_goal_id", ["", "   ", ".", "..", "../escape", "a/b", "a\\b"])
def test_require_registered_agent_id_rejects_invalid_goal_id_path_segments(
    tmp_path: Path, bad_goal_id: str
) -> None:
    registry_path = _write_registry(tmp_path, goals=[])
    with pytest.raises(ValueError, match="goal id"):
        require_registered_agent_id(
            registry_path=registry_path,
            goal_id=bad_goal_id,
            agent_id="codex",
            field="agent_id",
        )


def test_require_registered_agent_id_rejects_unregistered_goal_without_configure_hint(
    tmp_path: Path,
) -> None:
    registry_path = _write_registry(tmp_path, goals=[])
    with pytest.raises(ValueError) as exc_info:
        require_registered_agent_id(
            registry_path=registry_path,
            goal_id="missing-goal",
            agent_id="codex",
            field="agent_id",
        )
    message = str(exc_info.value)
    assert "goal 'missing-goal' is not registered" in message
    assert "configure-goal" not in message


def test_require_registered_agent_id_preserves_actionable_hint_for_registered_unscoped_goal(
    tmp_path: Path,
) -> None:
    state_file = _write_state_file(tmp_path, "goal-unscoped")
    registry_path = _write_registry(
        tmp_path,
        goals=[
            {
                "id": "goal-unscoped",
                "state_file": str(state_file),
                "coordination": {},
            }
        ],
    )
    with pytest.raises(ValueError) as exc_info:
        require_registered_agent_id(
            registry_path=registry_path,
            goal_id="goal-unscoped",
            agent_id="codex",
            field="agent_id",
        )
    message = str(exc_info.value)
    assert "has no coordination.registered_agents list" in message
    assert "loopx configure-goal --goal-id goal-unscoped --registered-agent codex --execute" in message


def test_require_registered_agent_id_accepts_registered_agent_and_strips_goal_whitespace(
    tmp_path: Path,
) -> None:
    state_file = _write_state_file(tmp_path, "goal-team")
    registry_path = _write_registry(
        tmp_path,
        goals=[
            {
                "id": "goal-team",
                "state_file": str(state_file),
                "coordination": {"registered_agents": ["agent-a", "supervisor-1"]},
            }
        ],
    )
    assert (
        require_registered_agent_id(
            registry_path=registry_path,
            goal_id="  goal-team  ",
            agent_id="supervisor-1",
            field="agent_id",
        )
        == "supervisor-1"
    )
    with pytest.raises(ValueError, match="registered_agents=agent-a, supervisor-1"):
        require_registered_agent_id(
            registry_path=registry_path,
            goal_id="goal-team",
            agent_id="other-agent",
            field="agent_id",
        )


@pytest.mark.parametrize(
    ("subcommand", "extra_args", "missing_goal_error"),
    [
        ("supervisor-observe", [], "goal 'nonexistent-goal-xyz' is not registered"),
        ("supervisor-event", ["list"], "goal 'nonexistent-goal-xyz' is not registered"),
        ("supervisor-prompt", [], "goal_id not found in registry"),
    ],
)
@pytest.mark.parametrize(
    ("bad_goal_id", "path_error"),
    [
        ("nonexistent-goal-xyz", None),
        ("../escape", "goal id must be a single path segment"),
        ("   ", "goal id is required"),
    ],
)
def test_supervisor_cli_commands_fail_closed_on_missing_or_invalid_goal(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    subcommand: str,
    extra_args: list[str],
    missing_goal_error: str,
    bad_goal_id: str,
    path_error: str | None,
) -> None:
    registry_path = _write_registry(tmp_path, goals=[])
    rc = main(
        [
            "--registry",
            str(registry_path),
            "--format",
            "json",
            subcommand,
            *extra_args,
            "--goal-id",
            bad_goal_id,
            "--agent-id",
            "supervisor-1",
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    expected_error = path_error or missing_goal_error
    assert expected_error in payload["error"]
    assert "configure-goal" not in payload["error"]


def test_supervisor_prompt_with_explicit_active_state_still_rejects_unregistered_goal(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry_path = _write_registry(tmp_path, goals=[])
    state_file = _write_state_file(tmp_path, "unregistered-goal")
    rc = main(
        [
            "--registry",
            str(registry_path),
            "--format",
            "json",
            "supervisor-prompt",
            "--goal-id",
            "unregistered-goal",
            "--agent-id",
            "supervisor-1",
            "--active-state",
            str(state_file),
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "goal 'unregistered-goal' is not registered" in payload["error"]
    assert "configure-goal" not in payload["error"]


def test_supervisor_cli_resolves_relative_common_runtime_root_from_other_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    goal_id = "goal-sup-rel"
    project_root = tmp_path / "project"
    project_root.mkdir(parents=True, exist_ok=True)
    registry_path = project_root / ".loopx" / "registry.json"
    expected_runtime_root = project_root / ".loopx" / "runtime"

    rc_boot = main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(expected_runtime_root),
            "--format",
            "json",
            "bootstrap",
            "--project",
            str(project_root),
            "--goal-id",
            goal_id,
            "--objective",
            "Verify supervisor relative runtime root resolution.",
        ]
    )
    assert rc_boot == 0, capsys.readouterr().out
    capsys.readouterr()

    rc_cfg = main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(expected_runtime_root),
            "--format",
            "json",
            "configure-goal",
            "--goal-id",
            goal_id,
            "--registered-agent",
            "agent-a",
            "--registered-agent",
            "supervisor-1",
            "--supervisor-agent",
            "supervisor-1",
            "--supervised-agent",
            "agent-a",
            "--execute",
        ]
    )
    assert rc_cfg == 0, capsys.readouterr().out
    capsys.readouterr()

    # Store a relative common_runtime_root so off-CWD resolution must anchor to registry_path.
    registry_data = json.loads(registry_path.read_text(encoding="utf-8"))
    registry_data["common_runtime_root"] = ".loopx/runtime"
    registry_path.write_text(json.dumps(registry_data, indent=2) + "\n", encoding="utf-8")

    supervisor_config = {
        "enabled": True,
        "agent_id": "supervisor-1",
        "supervised_agents": ["agent-a"],
        "mode": "proposal_only",
    }
    event_log = supervisor_event_log_path(expected_runtime_root, goal_id)
    record_supervisor_proposal(
        log_path=event_log,
        goal_id=goal_id,
        supervisor=supervisor_config,
        decision={
            "decision_id": "inject-rel-1",
            "kind": "inject",
            "target_agent_id": "agent-a",
            "message": "Check validation evidence.",
            "reason_codes": ["evidence-gap"],
            "evidence_refs": ["effect:1"],
        },
        execute=True,
    )

    unrelated_cwd = tmp_path / "elsewhere"
    unrelated_cwd.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(unrelated_cwd)

    rc_list = main(
        [
            "--registry",
            str(registry_path),
            "--format",
            "json",
            "supervisor-event",
            "list",
            "--goal-id",
            f" {goal_id} ",
            "--agent-id",
            "supervisor-1",
        ]
    )
    assert rc_list == 0
    list_payload = json.loads(capsys.readouterr().out)
    assert list_payload["ok"] is True
    assert list_payload["goal_id"] == goal_id
    assert list_payload["proposal_count"] == 1
    assert not (unrelated_cwd / ".loopx").exists()

    rc_obs = main(
        [
            "--registry",
            str(registry_path),
            "--format",
            "json",
            "supervisor-observe",
            "--goal-id",
            f" {goal_id} ",
            "--agent-id",
            "supervisor-1",
        ]
    )
    assert rc_obs == 0
    obs_payload = json.loads(capsys.readouterr().out)
    assert obs_payload["ok"] is True
    assert obs_payload["goal_id"] == goal_id
    assert [peer["agent_id"] for peer in obs_payload["peers"]] == ["agent-a"]
    assert not (unrelated_cwd / ".loopx").exists()

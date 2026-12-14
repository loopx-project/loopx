from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.host_mode_planner import (
    SUPPORTED_TURN_HOST_IDENTITIES,
    HostModePlanError,
    build_host_mode_plan,
)


def test_host_mode_plan_preserves_existing_goal_identity_selection() -> None:
    plan = build_host_mode_plan(
        goal_id="fixture-goal",
        user_intent="watch_each_turn",
        host_capabilities=["visible_session"],
        registered_agents=["codex-existing"],
        host_identity="codex-cli",
    )

    assert plan["agent_id"] == "codex-existing"
    assert plan["host_harness_capabilities"]["host_id"] == "codex-cli"
    assert "local_file_pointer_read" in plan["host_harness_capabilities"]["supported_capabilities"]
    assert plan["identity_contract"] == {
        "schema_version": "loopx_host_loop_identity_selection_v0",
        "agent_model": "peer_v1",
        "state": "single_registered_agent_selected",
        "activation_allowed": True,
        "selected_agent_id": "codex-existing",
        "registered_agents": ["codex-existing"],
        "action_required": False,
    }


def test_host_mode_plan_without_host_identity_fails_closed() -> None:
    plan = build_host_mode_plan(
        goal_id="fixture-goal",
        user_intent="watch_each_turn",
        host_capabilities=["visible_session"],
    )

    assert plan["selected_connector_id"] is None
    assert plan["selected_capability_ready"] is False
    assert plan["selected_turn_mapping"]["host"] is None
    assert "host_harness_capabilities" not in plan


def test_registered_harness_does_not_fill_missing_operator_capabilities() -> None:
    plan = build_host_mode_plan(
        goal_id="fixture-goal",
        user_intent="watch_each_turn",
        host_identity="claude-code",
    )

    assert plan["host_harness_capabilities"]["host_id"] == "claude"
    assert "verifier_hook" in plan["host_harness_capabilities"]["supported_capabilities"]
    assert plan["selected_capability_ready"] is False
    assert plan["selected_missing_host_capabilities"] == ["visible_session"]


def test_host_mode_commands_keep_the_explicit_registry_and_runtime(tmp_path: Path) -> None:
    registry_path = tmp_path / "test registry.json"
    runtime_root = tmp_path / "test runtime"
    plan = build_host_mode_plan(
        goal_id="fixture-goal",
        user_intent="watch_each_turn",
        host_capabilities=["visible_session"],
        host_identity="codex-cli",
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    commands = [plan["guard_command"], plan["next_preview_command"]]
    for transition in plan["transitions"]:
        commands.extend((transition["guard_command"], transition["target_turn_plan_command"]))
    for command in commands:
        parts = shlex.split(command)
        assert parts[parts.index("--registry") + 1] == str(registry_path)
        assert parts[parts.index("--runtime-root") + 1] == str(runtime_root)


@pytest.mark.parametrize(
    "bad_goal_id",
    ["", "   ", ".", "..", "../escape", "nested/goal", "nested\\goal", "bad\ngoal"],
)
def test_host_mode_plan_rejects_invalid_or_traversal_goal_id(bad_goal_id: str) -> None:
    with pytest.raises(HostModePlanError) as exc:
        build_host_mode_plan(goal_id=bad_goal_id, user_intent="watch_each_turn")
    assert exc.value.field == "goal_id"


def test_host_mode_plan_trims_valid_goal_id_for_payload_and_commands() -> None:
    plan = build_host_mode_plan(
        goal_id="  fixture-goal  ",
        user_intent="watch_each_turn",
        host_capabilities=["visible_session"],
        host_identity="codex-cli",
    )
    assert plan["goal_id"] == "fixture-goal"
    assert "--goal-id fixture-goal" in plan["guard_command"]
    assert "--goal-id fixture-goal" in plan["next_preview_command"]


@pytest.mark.parametrize("bad_cli_bin", ["", "   ", "-x", "loopx\necho bad"])
def test_host_mode_plan_rejects_invalid_cli_bin_as_typed_error(bad_cli_bin: str) -> None:
    with pytest.raises(HostModePlanError) as exc:
        build_host_mode_plan(
            goal_id="fixture-goal",
            user_intent="watch_each_turn",
            cli_bin=bad_cli_bin,
        )
    assert exc.value.field == "cli_bin"


@pytest.mark.parametrize("bad_agent_id", ["", "   ", "../bad", "bad/agent"])
def test_host_mode_plan_rejects_explicit_invalid_agent_id_without_widening(
    bad_agent_id: str,
) -> None:
    with pytest.raises(HostModePlanError) as exc:
        build_host_mode_plan(
            goal_id="fixture-goal",
            user_intent="watch_each_turn",
            agent_id=bad_agent_id,
        )
    assert exc.value.field == "agent_id"


@pytest.mark.parametrize(
    "bad_registered_agents",
    [[""], ["   "], ["valid-agent", "../bad"]],
)
def test_host_mode_plan_rejects_invalid_registered_agent_entries(
    bad_registered_agents: list[str],
) -> None:
    with pytest.raises(HostModePlanError) as exc:
        build_host_mode_plan(
            goal_id="fixture-goal",
            user_intent="watch_each_turn",
            registered_agents=bad_registered_agents,
        )
    assert exc.value.field == "registered_agents"


@pytest.mark.parametrize("blank_identity", ["", "   "])
def test_host_mode_plan_rejects_explicit_blank_host_identity(blank_identity: str) -> None:
    with pytest.raises(HostModePlanError) as exc:
        build_host_mode_plan(
            goal_id="fixture-goal",
            user_intent="watch_each_turn",
            host_identity=blank_identity,
        )
    assert exc.value.field == "host_identity"
    assert exc.value.suggestions == SUPPORTED_TURN_HOST_IDENTITIES


@pytest.mark.parametrize(
    ("extra_args", "expected_field"),
    [
        (["--goal-id", "   ", "--intent", "watch_each_turn"], "goal_id"),
        (["--goal-id", "../escape", "--intent", "watch_each_turn"], "goal_id"),
        (["--goal-id", "fixture-goal", "--cli-bin", "   ", "--intent", "watch_each_turn"], "cli_bin"),
        (["--goal-id", "fixture-goal", "--agent-id", "../bad", "--intent", "watch_each_turn"], "agent_id"),
        (["--goal-id", "fixture-goal", "--registered-agent", "   ", "--intent", "watch_each_turn"], "registered_agents"),
    ],
)
def test_host_mode_plan_cli_fails_closed_with_structured_json_and_markdown(
    tmp_path: Path,
    extra_args: list[str],
    expected_field: str,
) -> None:
    json_proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", "host-mode-plan", *extra_args],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert json_proc.returncode == 1, json_proc.stderr or json_proc.stdout
    assert json_proc.stderr == ""
    payload = json.loads(json_proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "host_mode_plan_error_v0"
    assert payload["field"] == expected_field

    md_proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "markdown", "host-mode-plan", *extra_args],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert md_proc.returncode == 1, md_proc.stderr or md_proc.stdout
    assert md_proc.stderr == ""
    assert "# LoopX Host Mode Plan Error" in md_proc.stdout
    assert f"- field: `{expected_field}`" in md_proc.stdout

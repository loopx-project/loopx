from __future__ import annotations

import shlex
from pathlib import Path

from loopx.host_mode_planner import build_host_mode_plan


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

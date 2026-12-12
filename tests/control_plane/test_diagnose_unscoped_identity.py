"""Issue 10939: an unscoped diagnose query explains its missing agent identity.

The missing-identity guard stays in quota evaluation. The interactive packet
must distinguish an unscoped query (no ``--agent-id`` on a clean peer_v1
registry) from a genuine registry migration, explain the missing identity, and
project a retry with explicitly registered identities instead of advising a
heartbeat rebuild on unscoped evidence alone.
"""

from __future__ import annotations

import json
from pathlib import Path

from examples.control_plane.quota_plan_fixtures import SCOPED_AGENT_ID, write_cli_fixture
from loopx.diagnose import collect_diagnosis
from loopx.control_plane.agents.identity import (
    REGISTRY_MIGRATION_UPGRADE_KIND,
    UNSCOPED_QUERY_UPGRADE_KIND,
    build_identity_aware_prompt_upgrade,
)

GOAL_ID = "near-limit-half"


def _peer_v1_goal(registered_agents: list[str]) -> dict[str, object]:
    return {
        "coordination": {
            "registered_agents": registered_agents,
            "agent_model": "peer_v1",
        }
    }


def _quota_commands(commands: list[str]) -> list[str]:
    return [command for command in commands if "quota should-run" in command]


def _identity_retry_commands(commands: list[str]) -> list[str]:
    return [
        command
        for command in _quota_commands(commands)
        if "--agent-id" in command.split("quota should-run", 1)[1]
    ]


def test_unscoped_query_guard_blocks_run_but_projects_identity_retry() -> None:
    upgrade = build_identity_aware_prompt_upgrade(
        _peer_v1_goal(["agent-a", "agent-b"]),
        goal_id="g1",
        agent_identity=None,
    )

    assert upgrade is not None
    # The missing-identity guard itself is kept: the query still cannot run.
    assert upgrade["blocks_should_run"] is True
    assert upgrade["required"] is True
    # The guard is typed as an unscoped query, not as a stale automation.
    assert upgrade["upgrade_kind"] == UNSCOPED_QUERY_UPGRADE_KIND
    assert upgrade["query_has_agent_id"] is False
    assert upgrade["registry_migration_required"] is False
    assert upgrade["migration_id"] is None
    assert upgrade["registered_agents"] == ["agent-a", "agent-b"]
    # Retry closes the query's identity gap with explicitly registered ids;
    # no heartbeat rebuild commands are projected from unscoped evidence.
    assert "agent_example_commands" not in upgrade
    assert [row["agent_id"] for row in upgrade["identity_retry_commands"]] == [
        "agent-a",
        "agent-b",
    ]
    for row in upgrade["identity_retry_commands"]:
        assert "--agent-id agent-a" in row["command"] or "--agent-id agent-b" in row["command"]
        assert row["command"].startswith("loopx --format json quota should-run --goal-id g1 ")


def test_registry_migration_guard_keeps_rebuild_guidance() -> None:
    legacy_goal = {
        "coordination": {
            "registered_agents": ["agent-a"],
            "agent_model": "peer_v1",
            "primary_agent": "agent-a",
        }
    }

    for agent_identity in (None, {"agent_id": "agent-a"}):
        upgrade = build_identity_aware_prompt_upgrade(
            legacy_goal,
            goal_id="g1",
            agent_identity=agent_identity,
        )

        assert upgrade is not None
        assert upgrade["upgrade_kind"] == REGISTRY_MIGRATION_UPGRADE_KIND
        assert upgrade["registry_migration_required"] is True
        assert upgrade["migration_id"]
        assert upgrade["completion_command"]
        # The installed-heartbeat rebuild guidance survives for this side.
        assert upgrade["agent_example_commands"]
        assert "identity_retry_commands" not in upgrade


def test_scoped_identity_on_clean_peer_v1_registry_needs_no_upgrade() -> None:
    assert (
        build_identity_aware_prompt_upgrade(
            _peer_v1_goal(["agent-a"]),
            goal_id="g1",
            agent_identity={"agent_id": "agent-a"},
        )
        is None
    )


def _collect(registry: Path, runtime: Path, *, agent_id: str | None) -> dict[str, object]:
    return collect_diagnosis(
        registry_path=registry,
        runtime_root_override=str(runtime),
        limit=5,
        goal_id=GOAL_ID,
        agent_id=agent_id,
    )


def test_diagnose_packet_unscoped_query_explains_missing_identity(
    tmp_path: Path,
) -> None:
    registry, runtime, _project = write_cli_fixture(tmp_path, scoped_agents=True)

    payload = _collect(registry, runtime, agent_id=None)
    selected = payload["selected"]
    assert isinstance(selected, dict)
    signals = selected["quota_signals"]
    assert isinstance(signals, dict)
    # Guard kept: the unscoped observation still cannot run a delivery turn.
    assert signals["effective_action"] == "automation_prompt_upgrade_required"
    assert signals["should_run"] is False

    upgrade = signals["automation_prompt_upgrade"]
    assert upgrade["upgrade_kind"] == UNSCOPED_QUERY_UPGRADE_KIND
    assert upgrade["query_has_agent_id"] is False
    assert upgrade["registry_migration_required"] is False
    assert upgrade["registered_agents"] == ["codex-main-control", SCOPED_AGENT_ID]
    assert selected["agent_id"] is None

    quota_commands = _quota_commands(selected["agent_commands"])
    # The unscoped evidence command is still projected, followed by retries
    # that close the identity gap with each explicitly registered identity.
    retry_commands = _identity_retry_commands(selected["agent_commands"])
    assert len(retry_commands) == 2
    assert any(f"--agent-id {SCOPED_AGENT_ID}" in command for command in retry_commands)
    assert all(
        command.split("quota should-run", 1)[1].index("--agent-id") > -1
        for command in retry_commands
    )
    assert len(quota_commands) == len(retry_commands) + 1
    assert not any("heartbeat-prompt" in command for command in selected["agent_commands"])


def test_diagnose_packet_scoped_query_is_normal_run_without_upgrade(
    tmp_path: Path,
) -> None:
    registry, runtime, _project = write_cli_fixture(tmp_path, scoped_agents=True)

    payload = _collect(registry, runtime, agent_id=SCOPED_AGENT_ID)
    selected = payload["selected"]
    assert isinstance(selected, dict)
    signals = selected["quota_signals"]
    assert isinstance(signals, dict)
    assert signals["effective_action"] == "normal_run"
    assert signals["should_run"] is True
    assert "automation_prompt_upgrade" not in signals
    assert selected["agent_id"] == SCOPED_AGENT_ID
    # Exactly the caller-scoped quota command; no extra retry projection.
    quota_commands = _quota_commands(selected["agent_commands"])
    assert len(quota_commands) == 1
    assert f"--agent-id {SCOPED_AGENT_ID}" in quota_commands[0]


def test_diagnose_packet_registry_migration_keeps_rebuild_guidance(
    tmp_path: Path,
) -> None:
    registry, runtime, _project = write_cli_fixture(tmp_path, scoped_agents=True)
    registry_data = json.loads(registry.read_text(encoding="utf-8"))
    for goal in registry_data["goals"]:
        if goal["id"] == GOAL_ID:
            goal["coordination"]["primary_agent"] = "codex-main-control"
    registry.write_text(json.dumps(registry_data), encoding="utf-8")

    payload = _collect(registry, runtime, agent_id=None)
    selected = payload["selected"]
    assert isinstance(selected, dict)
    signals = selected["quota_signals"]
    assert isinstance(signals, dict)

    upgrade = signals["automation_prompt_upgrade"]
    assert upgrade["upgrade_kind"] == REGISTRY_MIGRATION_UPGRADE_KIND
    assert upgrade["registry_migration_required"] is True
    assert upgrade["migration_id"]
    # The rebuild guidance stays on the migration side only.
    assert str(signals["recommended_action"]).startswith("Regenerate each installed heartbeat")
    assert _identity_retry_commands(selected["agent_commands"]) == []
    quota_commands = _quota_commands(selected["agent_commands"])
    assert len(quota_commands) == 1


def test_identity_retry_commands_are_bounded_by_roster_and_limit(
    tmp_path: Path,
) -> None:
    registry, runtime, _project = write_cli_fixture(tmp_path, scoped_agents=True)
    registry_data = json.loads(registry.read_text(encoding="utf-8"))
    for goal in registry_data["goals"]:
        if goal["id"] == GOAL_ID:
            goal["coordination"]["registered_agents"] = [
                "agent-1",
                "agent-2",
                "agent-3",
            ]
    registry.write_text(json.dumps(registry_data), encoding="utf-8")

    payload = _collect(registry, runtime, agent_id=None)
    selected = payload["selected"]
    assert isinstance(selected, dict)
    signals = selected["quota_signals"]
    assert isinstance(signals, dict)
    upgrade = signals["automation_prompt_upgrade"]
    # The roster stays complete; the projected retry commands stay bounded.
    assert upgrade["registered_agents"] == ["agent-1", "agent-2", "agent-3"]
    retry_commands = _identity_retry_commands(selected["agent_commands"])
    assert len(retry_commands) == 2
    bounded_retries = upgrade["identity_retry_commands"]
    assert [row["agent_id"] for row in bounded_retries] == ["agent-1", "agent-2"]

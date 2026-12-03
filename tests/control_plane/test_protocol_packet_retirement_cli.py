"""The real CLI output contract can omit the legacy observation safely."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.control_plane.quota.turn_envelope import COMPLETE_TURN_DECISION_VERSION
from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan
from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority, render_prompt
from loopx.presentation.renderers.turn_envelope_markdown import render_turn_context_markdown
from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload
from test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    TODO_ID,
    _initialize_fixture_authority,
    _run_cli,
    _write_fixture,
)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_real_cli_and_host_use_structured_contracts_without_packet(
    tmp_path: Path, provider: str
) -> None:
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider)
    turn_id = "packet-retirement-cli"
    guard = (
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        turn_id,
    )
    sources = []
    for capture in (tmp_path / "fresh", tmp_path / "replay"):
        code, view = _run_cli(registry, runtime, *guard,
                              "--decision-output-dir", str(capture), raw_guard=False)
        assert code == 0, view
        assert "protocol_action_packet" not in view
        source = read_cli_policy_payload(json.dumps(view), returncode=code)
        assert source == json.loads((capture / "decision.json").read_text(encoding="utf-8"))
        assert source["schema_version"] == COMPLETE_TURN_DECISION_VERSION
        assert "protocol_action_packet" not in source
        assert "protocol_action_packet:" not in render_turn_context_markdown(source)

        plan = build_loopx_turn_plan(source, host="generic-cli", execution_mode="isolated-headless",
                                     turn_instance_id=turn_id)
        request = build_loopx_turn_host_request(plan)
        assert request["schema_version"] == "loopx_turn_host_request_v1"
        assert "turn_envelope" not in request
        assert request["work_contract"] == source
        authority = extract_turn_authority(request)
        assert authority["primary_action"] == source["interaction_contract"]["agent_channel"]["primary_action"]
        prompt = render_prompt(authority)
        delivered, _ = json.JSONDecoder().raw_decode(prompt.split("Turn request:\n", 1)[1])
        assert delivered["turn_key"] == request["turn_key"]
        assert delivered["source_decision_hash"] == source["contract_binding"]["content_hash"]
        task = delivered["task_context"]
        assert task["selected_todo"]["todo_id"] == TODO_ID
        assert task["interaction_contract"]["agent_channel"]["primary_action"] == authority["primary_action"]
        assert "protocol_action_packet" not in task
        sources.append(source)

    fresh, replay = sources
    identity = fresh["heartbeat_receipt"]["settlement_identity"]
    assert identity and replay["heartbeat_receipt"]["settlement_identity"] == identity
    assert replay["heartbeat_receipt"]["status"] == "replayed"
    assert replay["rollout_event"]["appended"] is False

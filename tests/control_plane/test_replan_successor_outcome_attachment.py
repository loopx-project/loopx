"""A captured App replan can link its real successor through the outcome owner."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from hashlib import sha256

import pytest

from test_replan_successor_guard_reentry import AGENT, GOAL, ROOT, _fixture, stride_vision


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_app_replan_settlement_attaches_one_reviewed_outcome(tmp_path, monkeypatch, provider):
    cli, runtime, _ = _fixture(
        tmp_path, monkeypatch, provider, later_vision=True, future_monitor=False,
        handoff_mode="hard_lease",
    )
    own = ("primary-outcome", "other-outcome")
    foreign = "peer-outcome"
    for outcome_id, agent in [*((oid, AGENT) for oid in own), (foreign, "different-agent")]:
        before = cli("goal-acceptance", "inspect", "--goal-id", GOAL)
        document = tmp_path / f"{outcome_id}.json"
        document.write_text(json.dumps({
            "outcome_id": outcome_id,
            "owner_agent_id": agent,
            "objective": "Verify a synthetic delivery.",
            "requirements": [{"id": "independent-result", "description": "Verify the source independently."}],
            "source": {"ref": f"fixture:{outcome_id}", "summary": "Synthetic acceptance."},
        }))
        cli("goal-acceptance", "refine", "--goal-id", GOAL, "--agent-id", agent,
            "--document", str(document), "--expected-provider-revision", before["provider_revision"],
            "--operation-id", f"declare:{outcome_id}", "--execute")

    launcher = tmp_path / "loopx"
    launcher.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m loopx.cli "$@"\n')
    launcher.chmod(0o755)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))

    def invoke(args, expected_code=0):
        result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=60)
        assert result.stdout, result.stderr
        payload = json.loads(result.stdout)
        assert result.returncode == expected_code, payload
        return payload

    turn = "app-successor-outcome"
    capture = tmp_path / "capture"
    guard = invoke([str(launcher), "--cli-bin", str(launcher), "--registry", str(tmp_path / "registry.json"),
                    "--runtime-root", str(runtime), "--format", "json",
                    "quota", "should-run", "--codex-app", "--goal-id", GOAL, "--agent-id", AGENT,
                    "--turn-instance-id", turn, "--context-delivery", "off", "--decision-output-dir", str(capture)])
    decision = capture / "decision.json"
    raw = decision.read_bytes()
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    obligation = identity["replan_obligation_id"]
    writer = invoke([str(launcher), "--cli-bin", str(launcher), "--format", "json", "quota",
                     "replan-view", "--decision-file", str(decision), "--capture-sha256", sha256(raw).hexdigest(),
                     "--source-hash", guard["contract_binding"]["content_hash"], "--replan-stage", "writeback"])
    action = writer["successor_outcome_update"]
    assert set(action["candidate_outcome_ids"]) == set(own)
    assert writer["writeback"]["settlement_plan"]["identity"] == identity

    added = cli("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
                "--text", "Validate the primary outcome.", "--task-class", "advancement_task",
                "--action-kind", "validate", "--target-key", "fixture-primary-outcome",
                "--replan-obligation-id", obligation, "--turn-instance-id", turn)
    successor = added["replan_transition"]["successor_todo_id"]
    readback = shlex.split(action["authority_read_command"])
    acceptance = invoke(readback)
    envelope = action["attachment_template"]
    envelope["expected_provider_revision"] = acceptance["provider_revision"]
    envelope["refinement"]["todo_ids"] = [successor]
    path = tmp_path / "vision.json"
    vision = stride_vision(writer["stride_control"]["minimal_example"], evidence_ref="fixture:source-result")
    vision["todo_delta"] = [f"create:{successor}"]
    path.write_text(json.dumps(vision))

    base = shlex.split(added["settlement_plan"]["ordered_steps"][1]["command_template"])
    values = {"<validated_progress>": "fixture_successor", "<scale>": "implementation", "<outcome>": "outcome_progress"}
    refresh = [str(launcher), *[values.get(arg, arg) for arg in base[1:]],
               "--delivery-boundary", "semantic_closeout", "--agent-vision-json", str(path),
               "--no-global-sync", "--suppress-external-sinks", action["cli_option"]]

    envelope["refinement"]["outcome_id"] = foreign
    rejected = invoke([*refresh, json.dumps(envelope)], expected_code=1)
    assert rejected["appended"] is False and "goal_outcome_update" not in rejected

    envelope["refinement"]["outcome_id"] = own[0]
    command = [*refresh, json.dumps(envelope)]
    first = invoke(command)
    assert first["settlement_identity"] == identity
    assert first["settlement_progress"]["state"] == "settled"
    assert first["goal_outcome_update"]["ok"] is True
    replay = invoke(command)
    assert replay["settlement_result"]["receipts"] == first["settlement_result"]["receipts"]

    current = invoke(readback)
    outcomes = current["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
    assert [row["id"] for row in outcomes if successor in row["todo_ids"]] == [own[0]]
    assert decision.read_bytes() == raw

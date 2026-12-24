"""Closing a Monitor cannot orphan the review Turn which admitted its closeout."""
from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from loopx.control_plane.testing.quota_fixtures import quota_todo_item
from test_replan_successor_guard_reentry import AGENT, GOAL, TURN, _fixture
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    with managed_module_sqlite_runtime(tmp_path_factory, "monitor-replan-closeout-runtime"):
        yield


def _guard(call, turn: str = TURN):
    return call("quota", "should-run", "--goal-id", GOAL, "--agent-id", AGENT,
        "--runtime-profile", "generic_cli", "--turn-instance-id", turn)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("first", ["guard", "writeback"])
def test_monitor_closeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, first: str) -> None:
    monitor = quota_todo_item(
        todo_id="todo_monitor", title="Observe the external gate", archive_state="active",
        task_class="continuous_monitor", claimed_by=AGENT, action_kind="monitor",
        target_key="external-gate", cadence="30m", consecutive_no_change="5",
        next_due_at="2099-01-01T00:00:00Z", expires_at="2099-01-02T00:00:00Z",
    )
    call, _, index = _fixture(tmp_path, monkeypatch, provider, initial_todos=[monitor])
    # Only the live Monitor's current streak admits this review, not run history.
    index.write_text("")
    state = tmp_path / "project" / "ACTIVE_GOAL_STATE.md"
    state.write_text(state.read_text() + "\n## User Todo / Owner Review Reading Queue\n")
    admitted = _guard(call)
    assert admitted["decision"] == "autonomous_replan_required"
    assert admitted["autonomous_replan_obligation"]["triggers"][0]["kind"] == "monitor_no_change_streak"
    identity = admitted["heartbeat_receipt"]["settlement_identity"]
    assert identity["binding_kind"] == "autonomous_replan"
    actions = admitted["interaction_contract"]["cli_channel"]["next_cli_actions"]

    claim = call("todo", "claim", "--goal-id", GOAL, "--todo-id", monitor["todo_id"],
        "--agent-id", AGENT, "--claimed-by", AGENT)
    completed = call("todo", "complete", "--goal-id", GOAL, "--todo-id", monitor["todo_id"],
        "--agent-id", AGENT, "--claim-operation-id", claim["claim_operation_id"],
        "--evidence", "The declared external gate is covered.", "--no-follow-up")
    assert completed["ok"] is True
    listed = call("todo", "list", "--goal-id", GOAL, "--todo-id", monitor["todo_id"], "--include-archived")
    assert listed["todo"]["status"] == "done"

    if first == "guard":
        pending = _guard(call)
        assert pending["heartbeat_receipt"]["settlement_identity"] == identity
        assert pending["autonomous_replan_obligation"]["obligation_id"] == identity["replan_obligation_id"]
        assert pending["normal_delivery_allowed"] is False

    # A lifecycle transition is not itself the semantic review or a debit.
    premature = call(*shlex.split(actions[1])[1:], expected_code=1)
    assert premature.get("appended") is not True
    vision = tmp_path / "vision.json"
    vision.write_text(json.dumps({
        "schema_version": "goal_vision_replan_contract_v0", "state": "no_followup",
        "vision_patch": {"acceptance_summary": "The independently accepted source outcome is covered."},
        "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "stop",
            "prior_assumption": "The external gate still needs observation.",
            "observed_reality": "The declared gate is covered and no successor remains.",
            "retained": ["the independently accepted source contract"],
            "evidence_refs": ["evidence:gate-coverage"]},
    }))
    refresh = shlex.split(actions[0])[1:]
    values = {
        "--progress-result-class": "no_followup", "--progress-surface-id": "gate-coverage",
        "--progress-hypothesis-id": "covered-gate", "--progress-probe-kind": "closeout-review",
        "--progress-evidence-id": "evidence:gate-coverage",
    }
    for flag, value in values.items():
        refresh[refresh.index(flag) + 1] = value
    refreshed = call(*refresh, "--agent-vision-json", str(vision),
        "--progress-coverage-scope-id", "external-gate", "--progress-coverage-complete",
        "--no-global-sync", "--suppress-external-sinks")
    assert refreshed["settlement_progress"]["state"] == "spend_required"
    pending = _guard(call)
    assert pending["heartbeat_receipt"]["settlement_identity"] == identity
    assert pending["settlement_progress"]["state"] == "spend_required"
    spend = pending["interaction_contract"]["cli_channel"]["next_cli_actions"]
    assert len(spend) == 1
    spent = call(*shlex.split(spend[0])[1:])
    assert spent["appended"] is True
    assert spent["settlement_progress"]["state"] == "settled"
    assert call(*shlex.split(spend[0])[1:])["appended"] is False
    assert _guard(call)["effective_action"] == "heartbeat_settled_skip"
    next_turn = _guard(call, "turn-after-monitor-review")
    assert next_turn["ok"] is True
    assert next_turn["effective_action"] == "terminal_no_followup"
    observation = call("quota", "should-run", "--goal-id", GOAL, "--agent-id", AGENT,
        "--dry-run", "--scheduler-observation")
    for terminal in (next_turn, observation):
        assert terminal["effective_action"] == "terminal_no_followup"
        assert terminal["should_run"] is False
        assert terminal["recommended_action"] == terminal["reason"]
    assert next_turn["recommended_action"] != next_turn["active_state_next_action"]
    hint = next_turn["goal_route_hint"]
    assert hint["route_decision"] == next_turn["effective_action"]
    assert hint["reason"] == next_turn["recommended_action"]
    assert "current_agent_next_action" not in hint
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    assert sum(row.get("classification") == "quota_slot_spent" for row in rows) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_independent_acceptance_replan_does_not_reopen_a_settled_monitor_streak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    monitor = quota_todo_item(
        todo_id="todo_monitor", title="Observe the external gate", archive_state="active",
        task_class="continuous_monitor", claimed_by=AGENT, action_kind="monitor",
        target_key="external-gate", cadence="30m", consecutive_no_change="5",
        last_checked_at="2025-01-01T00:00:00Z", result_hash="stable-checksum",
        next_due_at="2099-01-01T00:00:00Z", expires_at="2099-01-02T00:00:00Z",
    )
    call, runtime, index = _fixture(tmp_path, monkeypatch, provider, initial_todos=[monitor])
    index.write_text("")
    state = tmp_path / "project" / "ACTIVE_GOAL_STATE.md"
    state.write_text(state.read_text() + "\n## User Todo / Owner Review Reading Queue\n")

    def record_blocker(guard, turn: str, *, vision_state: str, blocker: str) -> str:
        obligation = guard["autonomous_replan_obligation"]["obligation_id"]
        vision = tmp_path / f"{turn}-vision.json"
        vision.write_text(json.dumps({
            "schema_version": "goal_vision_replan_contract_v0", "state": vision_state,
            "vision_patch": {"acceptance_summary": "Validate the independent source artifact.",
                "advancement_policy": "as_needed"},
            "path_delta": {"outcome": "no_change", "prior_assumption": "The evidence could be read now.",
                "observed_reality": f"The evidence owner confirmed the independent blocker {blocker}.",
                "retained": ["The linked acceptance source."], "evidence_refs": [f"evidence:{blocker}"]},
        }))
        result = call("refresh-state", "--goal-id", GOAL, "--agent-id", AGENT,
            "--turn-instance-id", turn, "--replan-obligation-id", obligation,
            "--classification", "bounded_replan_progress", "--delivery-batch-scale", "single_surface",
            "--delivery-outcome", "outcome_gap", "--progress-result-class", "blocked",
            "--progress-blocker-id", blocker, "--progress-evidence-id", f"evidence:{blocker}",
            "--agent-vision-json", str(vision), "--settle-turn", "--settlement-receipt",
            "--no-global-sync", "--suppress-external-sinks")
        assert result["settlement_progress"]["state"] == "settled", result["settlement_progress"]
        ack = result["autonomous_replan_ack"]["semantic_delta"]
        assert ack["obligation_id"] == obligation
        assert ack["satisfying_outcomes"] == ["new_concrete_blocker"]
        return obligation

    monitor_review = _guard(call)
    assert monitor_review["autonomous_replan_obligation"]["triggers"][0]["kind"] == "monitor_no_change_streak"
    monitor_obligation = record_blocker(monitor_review, TURN,
        vision_state="vision_drift_detected", blocker="external-gate-artifact-unavailable")
    refinement = tmp_path / "independent-outcome.json"
    refinement.write_text(json.dumps({
        "outcome_id": "independent-artifact", "owner_agent_id": AGENT,
        "objective": "Verify the independent artifact checksum.",
        "requirements": [{"id": "checksum", "description": "Confirm the expected checksum."}],
        "source": {"ref": "request:verify-checksum", "summary": "Owner acceptance criterion"},
    }))
    revision = call("goal-acceptance", "inspect", "--goal-id", GOAL)["provider_revision"]
    call("goal-acceptance", "refine", "--goal-id", GOAL, "--agent-id", AGENT,
        "--document", str(refinement), "--operation-id", "declare-independent-checksum",
        "--expected-provider-revision", revision, "--execute")
    acceptance_turn = "turn-independent-acceptance-review"
    acceptance = _guard(call, acceptance_turn)
    assert "goal_outcome_uncovered" in {
        trigger["kind"] for trigger in acceptance["autonomous_replan_obligation"]["triggers"]
    }
    acceptance_obligation = record_blocker(acceptance, acceptance_turn,
        vision_state="active", blocker="independent-acceptance-owner-unavailable")
    assert acceptance_obligation != monitor_obligation

    next_turn = _guard(call, "turn-after-independent-acceptance")
    unexpected = next_turn.get("autonomous_replan_obligation")
    assert unexpected is None, (unexpected["obligation_id"], monitor_obligation, unexpected["triggers"])
    original = _guard(call)
    assert original["heartbeat_receipt"]["settlement_identity"] == monitor_review["heartbeat_receipt"]["settlement_identity"]
    assert original["effective_action"] == "heartbeat_settled_skip"

    from loopx.control_plane.todos.update_intent import MonitorPollObservation
    from loopx.todos import update_goal_todo

    observed = update_goal_todo(
        registry_path=tmp_path / "registry.json", runtime_root_arg=str(runtime),
        goal_id=GOAL, todo_id=monitor["todo_id"], role="agent", agent_id=AGENT,
        monitor_metadata=MonitorPollObservation(
            generated_at="2098-01-01T00:00:00Z", result_hash="stable-checksum",
            material_change=False, monitor_effect_id="new-independent-poll", cadence="30m",
            next_due_at="2099-01-01T00:00:00Z",
        ),
    )
    assert observed["monitor_poll_transition"]["consecutive_no_change"] == 6
    fresh = _guard(call, "turn-after-another-poll")["autonomous_replan_obligation"]
    assert fresh["triggers"][0]["kind"] == "monitor_no_change_streak"
    assert fresh["triggers"][0]["run_count"] == 6


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("progress_scope", ["normal", "dependency_observation"])
def test_replan_with_due_monitor_only_advertises_the_bound_duty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, progress_scope: str,
) -> None:
    monitor = quota_todo_item(
        todo_id="todo_watch", title="Observe an external change", archive_state="active",
        task_class="continuous_monitor", claimed_by=AGENT, action_kind="monitor",
        target_key="external-change", cadence="30m", next_due_at="2000-01-01T00:00:00Z",
        watch_only="true",
    )
    call, _, index = _fixture(tmp_path, monkeypatch, provider, initial_todos=[monitor],
                              later_vision=True, future_monitor=False)
    if progress_scope == "dependency_observation":
        rows = [json.loads(line) for line in index.read_text(encoding="utf-8").splitlines() if line.strip()]
        for row in rows:
            row["progress_scope"] = "dependency_observation"
        index.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    first = _guard(call)
    replay = _guard(call)
    assert first["heartbeat_receipt"]["settlement_identity"] == replay["heartbeat_receipt"]["settlement_identity"]
    for packet in (first, replay):
        assert packet["heartbeat_receipt"]["settlement_identity"]["binding_kind"] == "autonomous_replan"
        assert packet["execution_obligation"]["kind"] == "autonomous_replan_required"
        assert packet["selected_todo"] is None
        assert packet["agent_todo_summary"]["monitor_due_count"] == 1
        lane = packet.get("work_lane_contract") or {}
        assert not lane.get("must_attempt_work")
        assert lane.get("obligation") != "attempt_due_monitor"

    rejected = call("quota", "monitor-poll", "--goal-id", GOAL, "--agent-id", AGENT,
                    "--turn-instance-id", TURN, "--todo-id", monitor["todo_id"],
                    "--result-hash", "synthetic-observation", "--use-current-task-lease",
                    "--execute", expected_code=1)
    assert rejected["error_code"] == "heartbeat_receipt_identity_conflict"
    saved = call("todo", "list", "--goal-id", GOAL, "--todo-id", monitor["todo_id"])["todo"]
    assert saved["next_due_at"] == monitor["next_due_at"]
    assert not saved.get("last_checked_at")

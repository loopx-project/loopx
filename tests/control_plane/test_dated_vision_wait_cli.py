"""Real heartbeat coverage for an unbound, automatically scheduled Vision wait."""
from __future__ import annotations

from dataclasses import replace
import json
from math import ceil
import os
import shlex
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic

import pytest
from canonical_authority_fixture import initialize_canonical_source_fixture
from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload

from loopx.control_plane.effect_runtime import restart_effect_runtime

REPO = Path(__file__).resolve().parents[2]
GOAL = "scheduled-vision-fixture"
AGENT = "agent-scheduled"
TODO = "todo_scheduled_delivery"
FUTURE = "resume_at:2099-01-01T00:00:00Z"


@pytest.fixture
def isolated_effect(tmp_path: Path, monkeypatch):
    # Runtime-root alone does not isolate a managed Effect process.
    for variable in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(variable, str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    yield
    restart_effect_runtime()


def fixture(root: Path, resume: str = FUTURE, *, with_vision: bool = True) -> tuple[Path, Path, Path]:
    project, runtime = root / "project", root / "runtime"
    state = project / f".codex/goals/{GOAL}/ACTIVE_GOAL_STATE.md"
    state.parent.mkdir(parents=True)
    state.write_text(
        "---\nstatus: active\nowner_mode: goal\n"
        'objective: "Deliver the scheduled public fixture."\n'
        "updated_at: 2026-01-01T00:00:00Z\n---\n\n# Scheduled fixture\n\n"
        "## Objective\n\nDeliver the scheduled public fixture.\n\n"
        "## Next Action\n\n- Resume at the scheduled instant.\n\n"
        "## Agent Todo\n\n- [ ] [P1] Deliver the scheduled fixture.\n"
        f"  <!-- loopx:todo todo_id={TODO} status=deferred claimed_by={AGENT} "
        f"task_class=advancement_task action_kind=validate resume_when={resume} -->\n",
        encoding="utf-8",
    )
    registry = project / ".loopx/registry.json"
    registry.parent.mkdir()
    registry.write_text(json.dumps({
        "schema_version": "0.1", "common_runtime_root": str(runtime),
        "goals": [{"id": GOAL, "repo": str(project), "status": "active",
                   "domain": "scheduled-vision-fixture",
                   "adapter": {"kind": "read_only_project_map_v0", "status": "connected-read-only"},
                   "authority_sources": [],
                   "state_file": str(state.relative_to(project)),
                   "coordination": {"registered_agents": [AGENT], "agent_model": "peer_v1"},
                   "quota": {"compute": 1.0, "window_hours": 24, "allowed_slots": 20}}],
    }), encoding="utf-8")
    if not with_vision:
        return registry, runtime, state
    runs = runtime / f"goals/{GOAL}/runs"
    runs.mkdir(parents=True)
    run = {"goal_id": GOAL, "agent_id": AGENT,
           "classification": "scheduled_vision_fixture", "generated_at": "2026-01-01T00:00:00Z",
           "progress_scope": "agent_lane", "agent_vision": {
               "schema_version": "goal_vision_replan_contract_v0", "agent_id": AGENT,
               "state": "vision_drift_detected", "todo_delta": [f"activate:{TODO}"],
               "vision_patch": {"acceptance_summary": "Deliver this same scheduled fixture.",
                                "advancement_policy": "as_needed",
                                "replan_trigger_summary": "The scheduled acceptance remains open."}}}
    (runs / "vision.json").write_text(json.dumps(run), encoding="utf-8")
    (runs / "index.jsonl").write_text(json.dumps({**run, "json_path": str(runs / "vision.json")}) + "\n", encoding="utf-8")
    return registry, runtime, state


def cli(registry: Path, runtime: Path, *args: str) -> tuple[int, dict]:
    result = subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--registry", str(registry),
         "--runtime-root", str(runtime), "--format", "json", *args],
        cwd=REPO, env={**os.environ, "PYTHONPATH": str(REPO), "LOOPX_USAGE_PING": "0"},
        capture_output=True, text=True, check=False, timeout=90,
    )
    return result.returncode, read_cli_policy_payload(result.stdout, returncode=result.returncode)


def _local_output(registry: Path, runtime: Path, *args: str) -> tuple[int, str]:
    from contextlib import redirect_stdout
    from io import StringIO
    from loopx import entrypoint

    out = StringIO()
    with redirect_stdout(out):
        rc = entrypoint.main(["--format", "json", "--registry", str(registry),
                              "--runtime-root", str(runtime), *args])
    return rc, out.getvalue()


def _local_cli(registry: Path, runtime: Path, *args: str) -> tuple[int, dict]:
    """Exercise policy in this worker, leaving receipt replay to a new CLI process."""
    rc, stdout = _local_output(registry, runtime, *args)
    return rc, read_cli_policy_payload(stdout, returncode=rc)


def _replay_cli(registry: Path, runtime: Path, root: Path, monkeypatch, *args: str) -> tuple[int, dict]:
    """Read durable state from a fresh CLI and Effect namespace."""
    replay_root = root / "replay"
    replay_root.mkdir()
    with monkeypatch.context() as child:
        for variable in ("TMPDIR", "TEMP", "TMP"):
            child.setenv(variable, str(replay_root))
        return cli(registry, runtime, *args)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_mixed_replan_settles_after_return_removes_delegation(tmp_path, isolated_effect, provider):
    from loopx.control_plane.collaboration.peers import request

    registry, runtime, state = fixture(tmp_path)
    sender = "agent-reviewer"
    configuration = json.loads(registry.read_text())
    configuration["goals"][0]["coordination"]["registered_agents"].append(sender)
    registry.write_text(json.dumps(configuration))
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)
    run_path = runtime / f"goals/{GOAL}/runs/vision.json"
    initial_run = json.loads(run_path.read_text())
    initial_run["agent_vision"]["todo_delta"] = []
    run_path.write_text(json.dumps(initial_run))
    (run_path.parent / "index.jsonl").write_text(
        json.dumps({**initial_run, "json_path": str(run_path)}) + "\n"
    )

    def call(*argv, expected_code=0):
        code, data = cli(registry, runtime, *argv)
        assert code == expected_code, {key: data.get(key) for key in ("error_code", "error", "reason", "appended")}
        return data

    brief = {
        "schema_version": "collaboration_brief_v0",
        "purpose": "Return an existing, independently verified result.",
        "context": "The fixture source already has the result.",
        "constraints": [], "inputs": [], "acceptance": ["Return the verification."],
        "return_requirement": "Return the verified result to the requester.",
    }
    incoming = request(runtime, registry, GOAL, sender, AGENT, "fixture-return", brief)
    assert incoming["ok"]
    scope = ("--goal-id", GOAL, "--agent-id", AGENT)
    subject = (*scope, "--request-id", incoming["request_id"])
    turn = "mixed-review-original-turn"
    admitted = call("quota", "should-run", "--codex-app", "--context-delivery", "off",
                    *scope, "--turn-instance-id", turn)
    obligation = admitted["autonomous_replan_obligation"]
    kinds = {trigger["kind"] for trigger in obligation["triggers"]}
    assert {"vision_acceptance_gap", "unlinked_incoming_delegation"} <= kinds, kinds
    identity = admitted["heartbeat_receipt"]["settlement_identity"]
    assert identity["replan_obligation_id"] == obligation["obligation_id"]

    call("manager-inbox", "read", *subject)
    call("manager-inbox", "acknowledge", *subject, "--decision", "adopt", "--reason", "Return verified fixture.")
    report = ("manager-inbox", "report", *subject, "--phase", "conclusion", "--reply-text", "The verified artifact exists.", "--execute")
    first = call(*report)
    assert first["ok"]
    repeated = call(*report)
    assert repeated["ok"]
    recipient_inbox = call("manager-inbox", "read", *subject)
    assert recipient_inbox["items"][0]["receiver_followthrough"]["answer_owed"] is False
    late = request(runtime, registry, GOAL, sender, AGENT, "later-fixture-return", brief)
    assert late["ok"] and late["request_id"] != incoming["request_id"]

    vision = tmp_path / "return-vision.json"
    stride = admitted["replan_action_packet"]["stride_control"]["minimal_example"]
    vision.write_text(json.dumps({
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "vision_patch_proposed",
        "stride_decision": stride,
        "vision_patch": {"acceptance_summary": "The verified fixture result was returned to its source."},
        "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "replan",
                       "prior_assumption": "The caller still needs the result.",
                       "observed_reality": "The original request accepted the result.",
                       "retained": ["Original acceptance and release constraints."],
                       "evidence_refs": ["evidence:verified-fixture-return"]},
    }))
    settle = ("refresh-state", *scope, "--turn-instance-id", turn,
              "--replan-obligation-id", identity["replan_obligation_id"],
              "--classification", "verified_mixed_replan_return", "--delivery-batch-scale", "single_surface",
              "--delivery-boundary", "semantic_closeout", "--delivery-outcome", "outcome_progress",
              "--agent-vision-json", str(vision), "--progress-result-class", "advanced",
              "--progress-evidence-id", "evidence:verified-fixture-return",
              "--settle-turn", "--settlement-receipt", "--no-global-sync", "--suppress-external-sinks")
    wrong = ["unrelated-turn" if value == turn else value for value in settle]
    assert call(*wrong, expected_code=1).get("appended") is not True
    result = call(*settle)
    assert result["settlement_identity"] == identity
    assert result["settlement_progress"]["state"] == "settled"
    delta = result["autonomous_replan_ack"]["semantic_delta"]
    assert "vision_acceptance_gap" in delta["trigger_kinds"]
    assert delta["trigger_checkpoints"] == [
        {"kind": "unlinked_incoming_delegation", "frontier_revision": incoming["request_id"] + ":1"},
    ]
    spend = ("quota", "spend-slot", *scope, "--turn-instance-id", turn,
             "--replan-obligation-id", identity["replan_obligation_id"], "--slots", "1",
             "--source", "heartbeat", "--execute")
    replay = call(*spend)
    assert replay["settlement_identity"] == identity
    assert replay["idempotent_replay"] and not replay["appended"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("host", ["attached", "turn"])
@pytest.mark.parametrize("peer_append", [False, True])
def test_mixed_replan_settles_vision_after_linking_delegation_to_todo(tmp_path, isolated_effect, provider, host, peer_append):
    from loopx.control_plane.collaboration.peers import request

    registry, runtime, state = fixture(tmp_path)
    sender = "agent-reviewer"
    configuration = json.loads(registry.read_text())
    configuration["goals"][0]["coordination"]["registered_agents"].append(sender)
    if peer_append:
        configuration["goals"][0]["explore_graph"] = {"enabled": True}
    registry.write_text(json.dumps(configuration))
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)
    run_path = runtime / f"goals/{GOAL}/runs/vision.json"
    initial_run = json.loads(run_path.read_text())
    initial_run["agent_vision"]["todo_delta"] = []
    run_path.write_text(json.dumps(initial_run))
    (run_path.parent / "index.jsonl").write_text(
        json.dumps({**initial_run, "json_path": str(run_path)}) + "\n"
    )

    def call(*argv, expected_code=0):
        code, data = cli(registry, runtime, *argv)
        assert code == expected_code, {key: data.get(key) for key in ("error_code", "error", "reason", "appended")}
        return data

    brief = {
        "schema_version": "collaboration_brief_v0",
        "purpose": "Create and link bounded follow-up work during a Vision review.",
        "context": "A fresh delegation arrives while an open Vision gap requires review.",
        "constraints": [], "inputs": [], "acceptance": ["Link the work and settle the Vision review."],
        "return_requirement": "Return the verified outcome to the requester.",
    }
    incoming = request(runtime, registry, GOAL, sender, AGENT, "fixture-link-during-vision", brief)
    assert incoming["ok"]
    scope = ("--goal-id", GOAL, "--agent-id", AGENT)
    subject = (*scope, "--request-id", incoming["request_id"])
    guard = ("quota", "should-run", "--codex-app", "--context-delivery", "off", *scope, "--turn-instance-id")
    def record_peer_result(index):
        from datetime import datetime, timezone

        from loopx.capabilities.explore.result_log import (
            append_explore_result_event, build_explore_finding_event, build_explore_node_event, explore_result_log_path,
        )
        log = explore_result_log_path(runtime, GOAL)
        stamp = datetime.now(timezone.utc).isoformat()
        node = f"question-peer-{index}"
        append_explore_result_event(log, build_explore_node_event(
            goal_id=GOAL, agent_id=sender, node_id=node, node_kind="question", recorded_at=stamp,
            title=f"Peer question {index}"))
        append_explore_result_event(log, build_explore_finding_event(
            goal_id=GOAL, agent_id=sender, node_id=node, finding_id=f"finding-peer-{index}",
            title=f"Peer result {index}", recorded_at=stamp, status="confirmed", tags=["writeback-result"],
            work_binding={"goal_id": GOAL, "agent_id": sender, "todo_id": "todo_peer", "turn_instance_id": f"peer-{index}"}))

    if peer_append:
        for index in range(3):
            record_peer_result(index)
    turn = "mixed-vision-link-turn"
    if host == "attached":
        admitted = call(*guard, turn)
    else:
        from loopx.control_plane.quota.effect_program import SettlementIdentity
        from loopx.control_plane.quota.heartbeat_receipt import (
            ensure_turn_heartbeat_settlement_receipt, heartbeat_receipt_view,
        )
        plan = call("turn", "plan", *scope, "--host", "codex-cli", "--turn-instance-id", turn,
                    "--execution-mode", "isolated-headless",
                    "--include-transaction-detail")
        admitted = plan["work_contract"]
        assert plan["route"]["would_invoke_host"]
        channel = admitted["interaction_contract"]["cli_channel"]
        binding = SettlementIdentity.from_runtime_payload(channel["settlement_plan"]["identity"])
        event = ensure_turn_heartbeat_settlement_receipt(
            runtime, binding, semantic_replan_guard_scoped=True,
            semantic_replan_obligation_id=binding.replan_obligation_id,
            decision_at_admission=admitted,
            quota_spend_source="heartbeat",
        )
        admitted["heartbeat_receipt"] = heartbeat_receipt_view(event, turn_instance_id=turn, status="replayed")
    obligation = admitted["autonomous_replan_obligation"]
    kinds = {trigger["kind"] for trigger in obligation["triggers"]}
    assert {"vision_acceptance_gap", "unlinked_incoming_delegation"} <= kinds, kinds
    identity = admitted["heartbeat_receipt"]["settlement_identity"]
    assert identity["replan_obligation_id"] == obligation["obligation_id"]

    call("manager-inbox", "read", *subject)
    call("manager-inbox", "acknowledge", *subject, "--decision", "adopt", "--reason", "Track via linked Todo.")
    operation = "create-mixed-vision-successor"
    create = ("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
              "--text", "Deliver the delegated slice", "--task-class", "advancement_task",
              "--action-kind", "implement", "--target-key", "delegated-slice",
              "--operation-id", operation, "--turn-instance-id", turn, "--replan-obligation-id")
    read_operation = ("todo", "receipt", "--goal-id", GOAL, "--operation-id", operation)
    wrong_binding = call(*create, "replan-0000000000000000", expected_code=1)
    assert not wrong_binding.get("added")
    assert call(*read_operation)["status"] == "missing"
    todo = call(*create, identity["replan_obligation_id"])
    assert todo["settlement_identity"] == identity
    assert todo["replan_transition"]["outcome"] == "new_runnable_successor"
    assert call(*read_operation)["status"] == "found"
    call("manager-inbox", "link", *subject, "--related-todo-id", todo["todo_id"])
    duplicate = call(*create, identity["replan_obligation_id"], expected_code=1)
    assert not duplicate.get("added")

    vision = tmp_path / "linked-vision.json"
    stride = admitted["replan_action_packet"]["stride_control"]["minimal_example"]
    if peer_append:
        # Evict the reviewed source from the shared first page after admission.
        stride["explore_review"].update(disposition="used", considered_refs=["finding-peer-0"])
        record_peer_result(3)
    vision.write_text(json.dumps({
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "vision_patch_proposed",
        "stride_decision": stride,
        "vision_patch": {"acceptance_summary": "Linked the incoming delegation to runnable work while preserving Vision review."},
        "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "replan",
                       "prior_assumption": "The lane had no linked runnable advancement task.",
                       "observed_reality": "The incoming delegation is now linked to a runnable Todo.",
                       "retained": ["Original acceptance and release constraints."],
                       "evidence_refs": ["evidence:linked-delegation-todo"]},
    }))
    writeback = ("refresh-state", *scope, "--turn-instance-id", turn,
                 "--replan-obligation-id", identity["replan_obligation_id"],
                 "--classification", "verified_mixed_replan_link", "--delivery-batch-scale", "single_surface",
                 "--delivery-boundary", "semantic_closeout", "--delivery-outcome", "outcome_progress",
                 "--agent-vision-json", str(vision), "--progress-result-class", "advanced",
                 "--progress-evidence-id", "evidence:linked-delegation-todo",
                 "--no-global-sync", "--suppress-external-sinks")
    if peer_append:
        invalid = json.loads(vision.read_text())
        invalid["stride_decision"]["explore_review"]["considered_refs"] = ["finding-peer-3"]
        other = tmp_path / "undelivered.json"
        other.write_text(json.dumps(invalid))
        rejected = call(*(str(other) if arg == str(vision) else arg for arg in writeback), expected_code=1)
        assert rejected["replan_transition"]["reason_code"] == "stride_review_basis_mismatch" and not rejected.get("appended")
    result = call(*writeback)
    assert result["settlement_identity"] == identity
    assert result["settlement_progress"]["state"] == "spend_required"
    delta = result["autonomous_replan_ack"]["semantic_delta"]
    assert "vision_acceptance_gap" in delta["trigger_kinds"]
    assert delta["trigger_checkpoints"] == [
        {"kind": "unlinked_incoming_delegation", "frontier_revision": incoming["request_id"] + ":1"},
    ]

    held = call(*guard, "successor-after-link")
    assert held["effective_action"] == "unsettled_host_turn_recovery"
    assert held.get("selected_todo") is None and not held["normal_delivery_allowed"]

    spend = ("quota", "spend-slot", *scope, "--turn-instance-id", turn,
             "--replan-obligation-id", identity["replan_obligation_id"], "--slots", "1",
             "--source", "heartbeat", "--execute")
    applied = call(*spend)
    replayed = call(*spend)
    assert applied["settlement_identity"] == identity == replayed["settlement_identity"]
    assert applied["appended"] is True and replayed["appended"] is False and replayed["idempotent_replay"]

    successor = call(*guard, "successor-after-link")
    assert successor["effective_action"] == "normal_run"
    assert successor["selected_todo"]["todo_id"] == todo["todo_id"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_delegation_only_review_settles_original_revision_after_link(tmp_path, isolated_effect, provider):
    from loopx.control_plane.collaboration.peers import request

    registry, runtime, state = fixture(tmp_path, with_vision=False)
    sender = "agent-peer"
    configuration = json.loads(registry.read_text())
    configuration["goals"][0]["coordination"]["registered_agents"].append(sender)
    registry.write_text(json.dumps(configuration))
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)

    def call(*args, expected_code=0):
        code, payload = cli(registry, runtime, *args)
        assert code == expected_code, payload
        return payload

    scope = ("--goal-id", GOAL, "--agent-id", AGENT)
    guard = ("quota", "should-run", "--codex-app", "--context-delivery", "off", *scope, "--turn-instance-id")
    original_wait = call(*guard, "before-incoming-request")
    assert not original_wait["heartbeat_receipt"].get("settlement_identity")
    returned = request(runtime, registry, GOAL, sender, AGENT, "verify-published-artifact", {
        "schema_version": "collaboration_brief_v0",
        "purpose": "Independently verify a published artifact.",
        "context": "A previously unavailable source now supplies the artifact.",
        "constraints": [], "inputs": [], "acceptance": ["Verify the artifact."],
        "return_requirement": "Return the verification result to the requester.",
    })
    assert returned["ok"]
    subject = (*scope, "--request-id", returned["request_id"])
    turn = "incoming-delegation-review"
    admitted = call(*guard, turn)
    identity = admitted["heartbeat_receipt"]["settlement_identity"]
    assert identity["binding_kind"] == "autonomous_replan"
    trigger = admitted["autonomous_replan_obligation"]["triggers"]
    assert [row["kind"] for row in trigger] == ["unlinked_incoming_delegation"]
    exact_revision = returned["request_id"] + ":1"
    assert trigger[0]["frontier_revision"] == exact_revision
    call("manager-inbox", "read", *subject)
    call("manager-inbox", "acknowledge", *subject, "--decision", "adopt", "--reason", "Verify this source.")
    todo = call("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
                "--text", "Verify the published artifact", "--task-class", "advancement_task",
                "--action-kind", "validate", "--target-key", "published-artifact")
    call("manager-inbox", "link", *subject, "--related-todo-id", todo["todo_id"])

    actions = admitted["interaction_contract"]["cli_channel"]["next_cli_actions"]
    def projected(operation):
        argv = shlex.split(next(action for action in actions if operation in action))
        return argv[argv.index("--format") + 2:]

    replacements = {
        "<advanced|blocked|exploration_exhausted|no_followup>": "advanced",
        "<surface-id>": "published-artifact",
        "<hypothesis-id>": "artifact-ready",
        "<probe-kind>": "inspection",
        "<evidence-id>": "evidence:published-artifact",
    }
    writeback = [replacements.get(arg, arg) for arg in projected("refresh-state")]
    writeback += ["--no-global-sync", "--suppress-external-sinks"]
    different_turn = ["not-admitted" if arg == turn else arg for arg in writeback]
    denied = call(*different_turn, expected_code=1)
    assert denied.get("appended") is not True
    result = call(*writeback)
    assert result["settlement_identity"] == identity
    assert result["settlement_progress"]["state"] == "spend_required"
    delta = result["autonomous_replan_ack"]["semantic_delta"]
    assert delta["obligation_id"] == identity["replan_obligation_id"]
    assert delta["trigger_checkpoints"] == [
        {"kind": "unlinked_incoming_delegation", "frontier_revision": exact_revision},
    ]
    blocked = call(*guard, "successor-work")
    assert blocked["effective_action"] == "unsettled_host_turn_recovery"
    assert blocked.get("selected_todo") is None and not blocked["normal_delivery_allowed"]
    spend = projected("spend-slot")
    applied = call(*spend)
    replayed = call(*spend)
    assert applied["settlement_identity"] == identity == replayed["settlement_identity"]
    assert applied["appended"] is True and replayed["appended"] is False and replayed["idempotent_replay"]
    successor = call(*guard, "successor-work")
    assert successor["effective_action"] == "normal_run"
    assert successor["selected_todo"]["todo_id"] == todo["todo_id"]
    deferred = call("todo", "list", "--goal-id", GOAL, "--todo-id", TODO)
    assert deferred["todo"]["status"] == "deferred" and deferred["todo"]["resume_when"] == FUTURE


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_future_vision_wait_is_quiet_without_binding_or_poll(tmp_path, monkeypatch, provider):
    registry, runtime, state = fixture(tmp_path)
    if provider == "sqlite":
        monkeypatch.setenv("NODE_OPTIONS", os.environ.get("NODE_OPTIONS", "") + " --experimental-sqlite")
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)
    original_state = state.read_bytes()
    args = ("quota", "should-run", "--codex-app", "--goal-id", GOAL,
            "--agent-id", AGENT, "--turn-instance-id", "scheduled-before-due")
    rc, first = _local_cli(registry, runtime, *args)
    assert rc == 0, json.dumps(first)
    assert first["decision"] == "agent_scope_wait"
    assert first["heartbeat_receipt"]["status"] == "committed"
    assert "settlement_identity" not in first["heartbeat_receipt"]
    # An explicit unbound poll still fails closed; the repair changes guidance,
    # not the command's identity qualification.
    poll_rc, poll = cli(registry, runtime, "quota", "monitor-poll", "--execute",
                        "--codex-app", "--goal-id", GOAL, "--agent-id", AGENT,
                        "--turn-instance-id", "scheduled-before-due")
    assert poll_rc == 1, poll
    assert poll["error_code"] == "heartbeat_receipt_identity_conflict"
    contract = first["interaction_contract"]
    assert contract["agent_channel"]["must_attempt"] is False
    assert contract["agent_channel"]["quiet_noop_allowed"] is True
    assert contract["agent_channel"]["delivery_allowed"] is False
    assert not any("monitor-poll" in action for action in contract["cli_channel"]["next_cli_actions"])
    assert first["vision_wait_state"]["resume_when"] == FUTURE
    assert first["goal_frontier_projection"]["replan_required"] is False
    assert first["heartbeat_receipt"].get("closeout_required") is not True
    rc, replay = _replay_cli(registry, runtime, tmp_path, monkeypatch, *args)
    assert rc == 0, replay
    assert replay["heartbeat_receipt"]["status"] == "replayed"
    assert replay["interaction_contract"]["agent_channel"]["must_attempt"] is False
    assert "settlement_identity" not in replay["heartbeat_receipt"]
    assert replay["vision_wait_state"]["resume_when"] == FUTURE
    for turn in ("scheduled-next-wake", "scheduled-third-wake"):
        rc, later = _local_cli(registry, runtime, *args[:-1], turn)
        assert rc == 0, later
        assert later["effective_action"] == "agent_scope_wait"
        assert later["interaction_contract"]["agent_channel"]["must_attempt"] is False
        assert later["vision_wait_state"]["resume_when"] == FUTURE
        assert later["goal_frontier_projection"]["replan_required"] is False
    assert state.read_bytes() == original_state
    rc, listed = cli(registry, runtime, "todo", "list", "--goal-id", GOAL)
    assert rc == 0, listed
    scheduled = next(todo for todo in listed["todos"] if todo["todo_id"] == TODO)
    assert scheduled["status"] == "deferred"
    assert scheduled["resume_when"] == FUTURE
    runs = [json.loads(line) for line in (runtime / f"goals/{GOAL}/runs/index.jsonl").read_text().splitlines()]
    assert not any(run.get("classification") in ("quota_monitor_poll", "quota_slot_spent") for run in runs)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("optional_notice", [False, True])
def test_multiple_future_waits_keep_the_original_unbound_turn_quiet(
    tmp_path, monkeypatch, provider, optional_notice,
):
    registry, runtime, state = fixture(tmp_path)
    waiting_ids = [TODO, *(f"todo_scheduled_{index}" for index in range(6))]
    with state.open("a", encoding="utf-8") as output:
        for todo_id in waiting_ids[1:]:
            output.write(
                f"\n- [ ] [P1] Retain scheduled work {todo_id}.\n"
                f"  <!-- loopx:todo todo_id={todo_id} status=deferred claimed_by={AGENT} "
                f"task_class=advancement_task action_kind=validate resume_when={FUTURE} -->\n"
            )
        if optional_notice:
            output.write(
                "\n## User Todo / Owner Review Reading Queue\n\n"
                "- [ ] [P2] Review the optional public draft.\n"
                f"  <!-- loopx:todo todo_id=todo_optional_draft status=open "
                f"task_class=user_action bound_agent={AGENT} -->\n"
            )
    vision = runtime / f"goals/{GOAL}/runs/vision.json"
    run = json.loads(vision.read_text())
    run["agent_vision"]["todo_delta"] = [f"retain:{todo_id}" for todo_id in waiting_ids]
    vision.write_text(json.dumps(run), encoding="utf-8")
    (vision.parent / "index.jsonl").write_text(
        json.dumps({**run, "json_path": str(vision)}) + "\n", encoding="utf-8",
    )
    if provider == "sqlite":
        monkeypatch.setenv("NODE_OPTIONS", os.environ.get("NODE_OPTIONS", "") + " --experimental-sqlite")
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)
    original = state.read_bytes()
    args = ("quota", "should-run", "--codex-app", "--goal-id", GOAL,
            "--agent-id", AGENT, "--turn-instance-id", "multiple-scheduled-waits")
    for invoke, status in ((_local_cli, "committed"), (cli, "replayed")):
        rc, guard = invoke(registry, runtime, *args)
        assert rc == 0, guard
        assert guard["heartbeat_receipt"]["status"] == status
        assert guard["effective_action"] == "agent_scope_wait"
        assert guard["vision_wait_state"]["waiting_todo_count"] == len(waiting_ids)
        assert "settlement_identity" not in guard["heartbeat_receipt"]
        contract = guard["interaction_contract"]
        assert contract["agent_channel"]["must_attempt"] is False, contract
        assert contract["agent_channel"]["quiet_noop_allowed"] is True, contract
        assert contract["agent_channel"]["delivery_allowed"] is False
        assert contract["user_channel"]["action_required"] is False
        assert not any("monitor-poll" in action for action in contract["cli_channel"]["next_cli_actions"])
        assert guard["scheduler_hint"]["action"] == "backoff_until_state_change"
    assert state.read_bytes() == original
    runs = [json.loads(line) for line in (vision.parent / "index.jsonl").read_text().splitlines()]
    assert not any(run.get("classification") in ("quota_monitor_poll", "quota_slot_spent") for run in runs)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("scenario", ["before_due", "successor_due", "monitor_due", "unproven"])
def test_watch_only_monitor_preserves_dated_successor_wait(
    tmp_path, monkeypatch, provider, scenario,
):
    past = "2026-01-01T00:00:00Z"
    monitor = "todo_watch_only"
    monitor_due = past if scenario == "monitor_due" else FUTURE.removeprefix("resume_at:")
    resume = f"resume_at:{past}" if scenario == "successor_due" else FUTURE
    if scenario == "unproven":
        resume = "capacity_available:external_runner"
    registry, runtime, state = fixture(tmp_path, resume)
    review = "todo_independent_review"
    with state.open("a", encoding="utf-8") as output:
        output.write(
            "\n- [ ] [P1] Keep the independent review at its own scheduled instant.\n"
            f"  <!-- loopx:todo todo_id={review} status=deferred claimed_by={AGENT} "
            "task_class=advancement_task action_kind=validate resume_when=resume_at:2099-01-02T00:00:00Z -->\n"
            "\n- [ ] [P1] Observe feedback at its own scheduled instant.\n"
            f"  <!-- loopx:todo todo_id={monitor} status=open claimed_by={AGENT} "
            "task_class=continuous_monitor action_kind=external_evidence_poll "
            f"target_key=synthetic-feedback cadence=24h next_due_at={monitor_due} "
            f"watch_only=true unblocks_todo_id={TODO} -->\n"
        )
    vision = runtime / f"goals/{GOAL}/runs/vision.json"
    run = json.loads(vision.read_text())
    run["agent_vision"]["todo_delta"] = [f"retain:{TODO}", f"retain:{review}"]
    vision.write_text(json.dumps(run), encoding="utf-8")
    index = vision.parent / "index.jsonl"
    index.write_text(json.dumps({**run, "json_path": str(vision)}) + "\n", encoding="utf-8")
    if provider == "sqlite":
        monkeypatch.setenv("NODE_OPTIONS", os.environ.get("NODE_OPTIONS", "") + " --experimental-sqlite")
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)
    original = state.read_bytes()
    args = ("quota", "should-run", "--codex-app", "--goal-id", GOAL, "--agent-id", AGENT,
            "--available-capability", "network", "--available-capability", "external_evidence_poll",
            "--turn-instance-id")
    details = ("--include-detail", "agent-todos") if scenario == "unproven" else ()
    rc, first = _local_cli(registry, runtime, *args, "watch-first", *details)
    assert rc == 0, first
    if scenario == "successor_due":
        assert first["effective_action"] == "successor_replan_required"
        assert first["selected_todo"]["todo_id"] == TODO
    elif scenario == "monitor_due":
        assert first["effective_action"] == "normal_run"
        assert first["work_lane_contract"]["lane"] == "continuous_monitor"
        assert first["selected_todo"]["todo_id"] == monitor
    elif scenario == "before_due":
        assert first["heartbeat_receipt"]["status"] == "committed"
        rc, replay = cli(registry, runtime, *args, "watch-first")
        assert rc == 0, replay
        assert replay["heartbeat_receipt"]["status"] == "replayed"
        rc, later = _local_cli(registry, runtime, *args, "watch-second")
        assert rc == 0, later
        for guard in (first, replay, later):
            assert guard["effective_action"] == "monitor_quiet_skip"
            receipt = guard["heartbeat_receipt"]
            assert receipt["stall_observation"] == "not_applicable"
            assert "settlement_identity" not in receipt
            assert guard["goal_frontier_projection"]["replan_required"] is False
            assert guard["interaction_contract"]["agent_channel"]["quiet_noop_allowed"] is True
            assert guard["vision_wait_state"]["resume_when"] == FUTURE
    else:
        assert first["heartbeat_receipt"]["stall_observation"] == "appended"
        rc, replay = cli(registry, runtime, *args, "watch-first", *details)
        assert rc == 0, replay
        assert replay["heartbeat_receipt"]["status"] == "replayed"
        assert first["heartbeat_receipt"]["event_id"] == replay["heartbeat_receipt"]["event_id"]
        for guard in (first, replay):
            assert guard["effective_action"] == "monitor_quiet_skip"
            assert guard["vision_wait_state"]["resume_when"] == resume
            assert "settlement_identity" not in guard["heartbeat_receipt"]
    assert state.read_bytes() == original
    runs = [json.loads(line) for line in index.read_text().splitlines()]
    assert not any(run.get("classification") == "quota_slot_spent" for run in runs)
    assert sum(run.get("classification") == "quota_monitor_poll" for run in runs) == (scenario == "unproven")



@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_heartbeat_observes_blocked_successor_once_per_turn(
    tmp_path, monkeypatch, provider,
):
    wait = "capacity_available:external_runner"
    registry, runtime, state = fixture(tmp_path, wait)
    peer, peer_todo = "agent-peer", "todo_peer_wait"
    config = json.loads(registry.read_text())
    config["goals"][0]["coordination"]["registered_agents"].append(peer)
    registry.write_text(json.dumps(config), encoding="utf-8")
    with state.open("a", encoding="utf-8") as output:
        output.write(
            "\n- [ ] [P1] Retain independent peer work.\n"
            f"  <!-- loopx:todo todo_id={peer_todo} status=deferred claimed_by={peer} "
            f"task_class=advancement_task action_kind=validate resume_when={wait} -->\n"
        )
    index = runtime / f"goals/{GOAL}/runs/index.jsonl"
    peer_vision = json.loads((index.parent / "vision.json").read_text())
    peer_vision["agent_id"] = peer
    peer_vision["agent_vision"].update(agent_id=peer, todo_delta=[f"retain:{peer_todo}"])
    peer_path = index.parent / "peer-vision.json"
    peer_path.write_text(json.dumps(peer_vision), encoding="utf-8")
    with index.open("a", encoding="utf-8") as output:
        output.write(json.dumps({**peer_vision, "json_path": str(peer_path)}) + "\n")
    if provider == "sqlite":
        monkeypatch.setenv("NODE_OPTIONS", os.environ.get("NODE_OPTIONS", "") + " --experimental-sqlite")
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)
    args = ("quota", "should-run", "--codex-app", "--goal-id", GOAL, "--agent-id", AGENT,
            "--turn-instance-id")
    rc, first = _local_cli(registry, runtime, *args, "blocked-wait-first")
    assert rc == 0, first
    assert first["effective_action"] == "agent_scope_wait"
    assert first["heartbeat_receipt"]["stall_observation"] == "appended"
    assert "settlement_identity" not in first["heartbeat_receipt"]
    rc, replay = cli(registry, runtime, *args, "blocked-wait-first")
    assert rc == 0, replay
    assert replay["effective_action"] == "agent_scope_wait"
    assert replay["heartbeat_receipt"]["event_id"] == first["heartbeat_receipt"]["event_id"]
    for guard in (first, replay):
        contract = guard["interaction_contract"]
        assert contract["agent_channel"]["quiet_noop_allowed"] is True
        assert contract["agent_channel"]["must_attempt"] is False
        assert not any("monitor-poll" in action for action in contract["cli_channel"]["next_cli_actions"])

    peer_args = ("quota", "should-run", "--codex-app", "--goal-id", GOAL, "--agent-id", peer,
                 "--turn-instance-id")
    rc, independent = _local_cli(registry, runtime, *peer_args, "blocked-wait-first")
    assert rc == 0, independent
    assert independent["effective_action"] == "agent_scope_wait"
    assert independent["heartbeat_receipt"]["stall_observation"] == "appended"
    assert independent["heartbeat_receipt"]["event_id"] != first["heartbeat_receipt"]["event_id"]

    rc, second = cli(registry, runtime, *args, "blocked-wait-second")
    assert rc == 0, second
    assert second["effective_action"] == "autonomous_replan_required"
    trigger, = second["autonomous_replan_obligation"]["triggers"]
    assert trigger["kind"] == "blocked_successor_no_progress_repeat"
    assert trigger["run_count"] == 2
    runs = [json.loads(line) for line in index.read_text().splitlines()]
    observations = [run for run in runs if run.get("classification") == "quota_monitor_poll"]
    assert [(run["agent_id"], run["turn_instance_id"]) for run in observations] == [
        (AGENT, "blocked-wait-first"), (peer, "blocked-wait-first"), (AGENT, "blocked-wait-second"),
    ]
    assert observations[0]["monitor_target"]["frontier_identity"] == trigger["frontier_identity"]
    assert observations[1]["monitor_target"]["frontier_identity"] != trigger["frontier_identity"]
    assert not any(run.get("classification") == "quota_slot_spent" for run in runs)


def test_due_vision_wait_restores_explicit_resume(tmp_path, isolated_effect):
    registry, runtime, state = fixture(tmp_path, "resume_at:2026-01-01T00:00:00Z")
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider="sqlite")
    original = state.read_bytes()
    rc, guard = cli(registry, runtime, "quota", "should-run", "--codex-app",
                    "--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id", "scheduled-due")
    assert rc == 0, guard
    assert guard["effective_action"] == "successor_replan_required"
    assert guard["selected_todo"]["todo_id"] == TODO
    assert guard["interaction_contract"]["agent_channel"]["must_attempt"] is True
    assert guard["interaction_contract"]["agent_channel"]["delivery_allowed"] is False
    assert any("todo update" in action and "--clear-resume-when" in action
               for action in guard["interaction_contract"]["cli_channel"]["next_cli_actions"])
    assert "vision_wait_state" not in guard
    assert guard["scheduler_hint"]["action"] == "run_now"
    assert all(limit is None for limit in guard["scheduler_hint"]["unchanged_poll"]["limits"].values())
    assert state.read_bytes() == original


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_automatic_wait_does_not_remove_a_real_user_gate(tmp_path, isolated_effect, provider):
    registry, runtime, state = fixture(tmp_path)
    with state.open("a", encoding="utf-8") as output:
        output.write(
            "\n## User Todo / Owner Review Reading Queue\n\n"
            "- [ ] [P0] Approve the protected publication.\n"
            f"  <!-- loopx:todo todo_id=todo_publication_gate status=open "
            f"task_class=user_gate blocks_agent={AGENT} -->\n"
        )
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)
    original = state.read_bytes()
    rc, guard = cli(registry, runtime, "quota", "should-run", "--codex-app",
                    "--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id", "gated-scheduled-work")
    assert rc == 0, guard
    contract = guard["interaction_contract"]
    assert contract["user_channel"]["action_required"] is True
    assert contract["agent_channel"]["delivery_allowed"] is False
    assert contract["agent_channel"]["quiet_noop_allowed"] is False
    assert contract["cli_channel"]["spend_allowed_now"] is False
    assert state.read_bytes() == original


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_real_cli_worker_keeps_automatic_wait_alive_and_honors_explicit_stop(
    tmp_path, isolated_effect, monkeypatch, provider,
):
    from argparse import Namespace
    from loopx.control_plane.goals.activation_service import set_goal_activation_state

    monkeypatch.syspath_prepend(str(REPO / "scripts"))
    import external_scheduler_worker as worker

    registry, runtime, state = fixture(tmp_path)
    if provider == "sqlite":
        monkeypatch.setenv("NODE_OPTIONS", os.environ.get("NODE_OPTIONS", "") + " --experimental-sqlite")
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)
    original_state = state.read_bytes()
    packets, sleeps = [], []

    def real_probe(command, **kwargs):
        # Compare the actual worker view with the full CLI's policy diagnostics
        # on the same authority state. Neither observer starts a Turn.
        args = command[command.index("quota"):]
        assert args[-1] == "--scheduler-observation"
        started = monotonic()
        rc, packet = cli(registry, runtime, *args)
        raw_rc, raw = cli(registry, runtime, *args[:-1], "--context-delivery", "off",
                          "--include-detail", "scheduler")
        assert rc == raw_rc == 0, (packet, raw)
        tick, source = worker.parse_tick(packet), worker.parse_tick(raw)
        remaining, source_remaining = tick.recheck_after_seconds, source.recheck_after_seconds
        if source_remaining is not None:
            assert remaining is not None and 0 <= remaining - source_remaining <= ceil(monotonic() - started)
        else:
            assert remaining is None
        assert replace(tick, recheck_after_seconds=source_remaining) == source
        assert not packet.get("heartbeat_receipt")
        packets.append(raw)
        return packet

    def advance_host(seconds):
        sleeps.append(seconds)
        assert len(sleeps) <= 4, "explicit stop must end the actual worker"
        if len(sleeps) == 4:
            stopped = set_goal_activation_state(
                registry_path=registry,
                goal_id=GOAL,
                state="stopped",
                reason="The Host explicitly stopped the scheduled wait.",
                actor_kind="owner",
                execute=True,
            )
            assert stopped["readback"]["verified"] is True, stopped

    monkeypatch.setattr(worker, "run_quota_should_run", real_probe)
    monkeypatch.setattr(worker, "_run_wake", lambda *a, **kw: pytest.fail("a pending wait cannot wake the model"))
    args = Namespace(cli_bin="loopx", registry=str(registry), runtime_root=str(runtime),
        runtime_profile="generic_cli", goal_id=GOAL, agent_id=AGENT,
        state_file=str(tmp_path / "scheduler-state.json"), once=False, wake_cmd="unused",
        error_backoff_seconds=5, quota_timeout_seconds=90, wake_timeout_seconds=None)
    assert worker.run_worker(args, sleep=advance_host) == 0
    assert sleeps == [600, 1200, 1800, 3600]
    assert len(packets) == 5
    for packet in packets[:-1]:
        assert packet["should_run"] is False
        assert packet["vision_wait_state"]["automatic_resume"] is True
        hint = packet["scheduler_hint"]
        assert hint["action"] == "backoff_until_state_change"
        assert all(limit is None for limit in hint["unchanged_poll"]["limits"].values())
        assert set(hint["unchanged_poll"]["after_limits"].values()) == {"continue"}
        assert hint["unchanged_poll"]["final_quota_replan_check_enabled"] is False
    assert packets[-1]["scheduler_hint"]["action"] == "stop_until_explicit_resume"
    assert packets[-1]["scheduler_hint"]["cadence_class"] == "goal_stopped"
    assert state.read_bytes() == original_state
    runs = [json.loads(line) for line in (runtime / f"goals/{GOAL}/runs/index.jsonl").read_text().splitlines()]
    assert not any(run.get("classification") in ("quota_monitor_poll", "quota_slot_spent") for run in runs)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_deferred_todo_without_vision_wakes_original_agent_at_deadline(tmp_path, isolated_effect, monkeypatch, provider):
    from argparse import Namespace
    from datetime import datetime, timedelta, timezone
    from loopx.control_plane.runtime import time as runtime_time

    monkeypatch.syspath_prepend(str(REPO / "scripts"))
    import external_scheduler_worker as worker

    now = datetime.now(timezone.utc).replace(microsecond=0)
    due = now + timedelta(hours=2, seconds=17)

    class FixtureDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(runtime_time, "datetime", FixtureDatetime)
    registry, runtime, state = fixture(tmp_path, f"resume_at:{due.isoformat()}", with_vision=False)
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)
    observations = []
    wakes = []

    def command(*args):
        rc, stdout = _local_output(registry, runtime, *args)
        data = json.loads(stdout)
        assert rc == 0, data
        return data

    def probe(argv, **kwargs):
        guard = command(*argv[argv.index("quota"):])
        if not observations:
            # The managed runtime and CLI host consume the same scoped due time.
            managed = command(
                "quota", "should-run", "--goal-id", GOAL, "--agent-id", AGENT,
                "--host-surface", "generic_cli", "--scheduler-owner", "goal_runtime",
                "--execution-mode", "interactive", "--context-delivery", "off",
            )
            continuation = managed["scheduler_hint"]["goal_runtime_continuation"]
            assert continuation["disposition"] == "defer"
            local = guard["scheduler_hint"]["cold_path_detail"]["local_scheduler"]
            assert continuation["recheck_after_seconds"] == local["recheck_after_seconds"] == 7217
        observations.append(guard)
        return guard

    def sleep(seconds):
        nonlocal now
        assert 0 < seconds <= (due - now).total_seconds()
        now += timedelta(seconds=seconds)
        assert len(observations) < 20

    def wake(*args, **kwargs):
        guard = observations[-1]
        assert now == due and not wakes
        assert guard["effective_action"] == "successor_replan_required"
        assert guard["selected_todo"]["todo_id"] == TODO
        source = command("quota", "should-run", "--goal-id", GOAL, "--agent-id", AGENT,
                         "--runtime-profile", "generic_cli", "--context-delivery", "off",
                         "--include-detail", "scheduler")
        assert worker.parse_tick(guard) == worker.parse_tick(source)
        assert source["interaction_contract"]["agent_channel"]["delivery_allowed"] is False
        updated = command("todo", "update", "--goal-id", GOAL, "--agent-id", AGENT,
                          "--todo-id", TODO, "--status", "open", "--clear-resume-when",
                          "--reason", "Scheduled condition satisfied")
        assert updated.get("ok"), updated
        readback = command("todo", "list", "--goal-id", GOAL, "--todo-id", TODO)
        assert readback["todo"]["status"] == "open"
        assert readback["todo"]["todo_id"] == TODO
        wakes.append(TODO)
        return worker.CappedProcessResult(75, b"", None)

    monkeypatch.setattr(worker, "run_quota_should_run", probe)
    monkeypatch.setattr(worker, "_run_wake", wake)
    args = Namespace(cli_bin="loopx", registry=str(registry), runtime_root=str(runtime),
                     runtime_profile="generic_cli", goal_id=GOAL, agent_id=AGENT,
                     state_file=str(tmp_path / "worker.json"), once=False, wake_cmd="fixture",
                     wake_stop_exit_code=75, error_backoff_seconds=5, quota_timeout_seconds=30,
                     wake_timeout_seconds=None)
    assert worker.run_worker(args, sleep=sleep) == 0
    assert wakes == [TODO] and len(observations) > 3
    assert all(not item["interaction_contract"]["agent_channel"]["must_attempt"] for item in observations[:-1])


def test_independent_work_is_not_silenced_by_scheduled_wait(tmp_path, isolated_effect):
    registry, runtime, state = fixture(tmp_path)
    with state.open("a", encoding="utf-8") as output:
        output.write("\n- [ ] [P2] Validate independent public evidence.\n"
                     f"  <!-- loopx:todo todo_id=todo_independent status=open claimed_by={AGENT} "
                     "task_class=advancement_task action_kind=validate -->\n")
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider="sqlite")
    rc, guard = cli(registry, runtime, "quota", "should-run", "--codex-app",
                    "--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id", "independent-work")
    assert rc == 0, guard
    assert guard["selected_todo"]["todo_id"] == "todo_independent"
    assert guard["interaction_contract"]["agent_channel"]["must_attempt"] is True
    assert guard["interaction_contract"]["agent_channel"]["delivery_allowed"] is True


def test_bound_monitor_keeps_exact_turn_and_agent_fences(tmp_path, isolated_effect):

    registry, runtime, state = fixture(tmp_path)
    with state.open("a", encoding="utf-8") as output:
        output.write("\n- [ ] [P1-monitor] Observe a public result.\n"
                     f"  <!-- loopx:todo todo_id=todo_result_monitor status=open claimed_by={AGENT} "
                     "task_class=continuous_monitor action_kind=observe target_key=public-result "
                     "cadence=10m next_due_at=2026-01-01T00:00:00Z -->\n")
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state)
    rc, guard = cli(registry, runtime, "quota", "should-run", "--codex-app",
                    "--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id", "bound-monitor")
    assert rc == 0, guard
    assert guard["heartbeat_receipt"]["settlement_identity"]["todo_id"] == "todo_result_monitor"
    assert guard["interaction_contract"]["agent_channel"]["must_attempt"] is True
    original = state.read_bytes()
    for turn, agent in [("stale-monitor-turn", AGENT), ("bound-monitor", "agent-foreign")]:
        rc, refused = cli(registry, runtime, "quota", "monitor-poll", "--execute", "--codex-app",
                          "--goal-id", GOAL, "--agent-id", agent, "--turn-instance-id", turn,
                          "--todo-id", "todo_result_monitor", "--result-hash", "public-result-1")
        assert rc == 1, refused
        assert refused["error_code"] == "heartbeat_receipt_identity_conflict"
        assert state.read_bytes() == original
    rc, poll = cli(registry, runtime, "quota", "monitor-poll", "--execute", "--codex-app",
                   "--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id", "bound-monitor",
                   "--todo-id", "todo_result_monitor", "--result-hash", "public-result-1")
    assert rc == 0, poll
    assert poll["appended"] is True
    assert poll["material_change"] is False
    rc, after = cli(registry, runtime, "quota", "should-run", "--codex-app",
                    "--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id", "after-monitor")
    assert rc == 0, after
    assert after["effective_action"] != "unsettled_host_turn_recovery"
    assert after["interaction_contract"]["agent_channel"]["must_attempt"] is False


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("historical_gap", [False, True])
def test_blocked_replan_closes_without_debit_and_retains_scheduled_work(
    tmp_path, isolated_effect, monkeypatch, provider, historical_gap,
):
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos

    registry, runtime, state = fixture(tmp_path)
    with state.open("a", encoding="utf-8") as output:
        output.write(
            "\n- [ ] [P1-monitor] Observe the existing public source.\n"
            f"  <!-- loopx:todo todo_id=todo_review_source status=open claimed_by={AGENT} "
            "task_class=continuous_monitor action_kind=observe target_key=public-source "
            "cadence=30m next_due_at=2099-01-01T00:00:00Z "
            "consecutive_no_change=8 max_no_change_before_replan=5 result_hash=source-v1 -->\n"
        )
        if historical_gap:
            output.write(
                "\n- [x] [P1] Retain an independent completed result.\n"
                f"  <!-- loopx:todo todo_id=todo_prior_result status=done claimed_by={AGENT} "
                "task_class=advancement_task action_kind=validate completion_continuation=active_goal -->\n"
                "\n- [ ] [P1] Keep the peer's independent work.\n"
                "  <!-- loopx:todo todo_id=todo_peer_work status=open claimed_by=peer-worker "
                "task_class=advancement_task action_kind=validate -->\n"
            )
    if historical_gap:
        # Peer work keeps the shared Goal advancing but is not selectable by
        # this Agent; its old lifecycle warning must not veto another duty.
        document = json.loads(registry.read_text())
        document["goals"][0]["coordination"]["registered_agents"].append("peer-worker")
        registry.write_text(json.dumps(document))
    if provider == "sqlite":
        monkeypatch.setenv("NODE_OPTIONS", os.environ.get("NODE_OPTIONS", "") + " --experimental-sqlite")
    # Provision the synthetic canonical source before exercising real CLI reads;
    # normal readers must not fall back to an unmigrated Markdown source.
    todos = parse_active_state_todos(state.read_text(), item_limit=None)["agent_todos"]["items"]
    initialize_canonical_authority(
        runtime, GOAL,
        build_todo_runtime_shadow_projection(goal_id=GOAL, handoff_mode="soft_claim", todos=todos),
        state_path=state, provider=provider,
    )
    rc, before = _local_cli(registry, runtime, "todo", "list", "--goal-id", GOAL)
    assert rc == 0, before
    if historical_gap:
        assert before["agent_todos"]["completed_without_successor_count"] == 1
    heartbeat = ("quota", "should-run", "--codex-app", "--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id")
    turn = "blocked-source-review"
    rc, guard = cli(registry, runtime, *heartbeat, turn, "--app-automation-current-rrule", "FREQ=MINUTELY;INTERVAL=59")
    assert rc == 0, guard
    assert guard["effective_action"] == "autonomous_replan_required"
    assert [row["kind"] for row in guard["autonomous_replan_obligation"]["triggers"]] == [
        "monitor_no_change_streak",
    ]
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    obligation = identity["replan_obligation_id"]
    assert identity["binding_kind"] == "autonomous_replan"
    assert "todo_id" not in identity
    schedule = guard["scheduler_hint"]["app_automation"]
    assert schedule["host_action"] == "update_current_heartbeat_rrule"
    followups = {name: schedule[name]["cli_args"] for name in ("ack_hint", "failure_hint")}
    observation_args = (
        "quota", "should-run", "--codex-app", "--dry-run", "--scheduler-observation",
        "--goal-id", GOAL, "--agent-id", AGENT, "--settled-replan-turn-id", turn,
    )
    rc, still_open = _local_cli(registry, runtime, *observation_args)
    assert rc == 1 and still_open["ok"] is False, still_open
    assert "scheduler_handoff" not in still_open
    failure = followups["failure_hint"]
    preview_args = ["--dry-run" if arg == "--execute" else arg for arg in failure]
    rc, active_preview = cli(registry, runtime, *preview_args[preview_args.index("quota"):])
    assert rc == 0, active_preview
    assert active_preview["schema_version"] == "loopx_scheduler_host_followup_result_v0"
    assert active_preview["scheduler_state_mutated"] is False
    vision = {
        "schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
        "todo_delta": [f"retain:{TODO}"],
        "vision_patch": {"acceptance_summary": "The scheduled delivery remains unqualified.",
                         "advancement_policy": "as_needed",
                         "replan_trigger_summary": "Retain the pending scheduled work and original acceptance."},
        "path_delta": {"outcome": "continue", "prior_assumption": "The source streak needs review.",
                       "observed_reality": "The canonical delivery still waits at its original deadline.",
                       "retained": ["The original unfinished delivery and source observation."],
                       "evidence_refs": ["evidence:canonical-scheduled-work"]},
    }
    control = guard["replan_action_packet"].get("stride_control")
    if control:
        vision["stride_decision"] = {
            "schema_version": "stride_decision_v2", "strategy_version": "evidence_conditioned_v1",
            "reference_context_id": control["reference_context_id"],
            "reference_obligation_id": obligation, "basis": "uncertain_evidence", "action": "verify",
            "axes": {axis: {"plan": "Verify the existing delivery when its source is ready.",
                            "reason": "A pending dependency does not justify duplicate execution."}
                     for axis in ("work_slice", "route_distance", "validation_scope")},
            "next_probe": {"scope": "The original scheduled delivery.",
                           "prediction": "Resume only after its original condition is ready.",
                           "adoption_criterion": "Current source and original acceptance qualify execution.",
                           "cost_bound": "No source poll or repeated work before the deadline.",
                           "minimum_evidence": "Canonical resume readback and applicable source evidence."},
        }
    packet = tmp_path / "review.json"
    packet.write_text(json.dumps(vision), encoding="utf-8")
    refresh_args = (
        "refresh-state", "--goal-id", GOAL, "--agent-id", AGENT,
        "--replan-obligation-id", obligation, "--turn-instance-id", turn,
        "--classification", "blocked_source_review", "--progress-scope", "agent_lane",
        "--delivery-batch-scale", "single_surface", "--delivery-boundary", "semantic_closeout",
        "--delivery-outcome", "outcome_gap", "--progress-result-class", "blocked",
        "--progress-blocker-id", "source-not-ready", "--progress-evidence-id", "evidence:canonical-scheduled-work",
        "--agent-vision-json", str(packet),
    )
    unchanged_state = state.read_bytes()
    other_obligation = obligation[:-1] + ("0" if obligation[-1] != "0" else "1")
    for flag, value in (
        ("--turn-instance-id", "unadmitted-turn"),
        ("--agent-id", "foreign-agent"),
        ("--replan-obligation-id", other_obligation),
    ):
        wrong = list(refresh_args)
        wrong[wrong.index(flag) + 1] = value
        rc, refused = _local_cli(registry, runtime, *wrong)
        assert rc == 1, refused
        assert refused["ok"] is False and not refused.get("appended"), refused
        assert state.read_bytes() == unchanged_state
    rc, refreshed = cli(registry, runtime, *refresh_args)
    assert rc == 0, json.dumps(refreshed)
    assert refreshed["settlement_identity"] == identity
    assert refreshed["autonomous_replan_ack"]["semantic_delta"]["accepted"] is True
    assert refreshed["settlement_progress"]["state"] == "settled", refreshed["settlement_progress"]
    assert refreshed["settlement_progress"]["closeout_kind"] == "typed_blocked_writeback_no_spend"
    settled_state = state.read_bytes()
    rollout_path = runtime / f"goals/{GOAL}/rollout-event-log.jsonl"
    settled_rollout = rollout_path.read_bytes()
    scheduler_directory = runtime / f"goals/{GOAL}/scheduler-state"
    retained_scheduler = {path.relative_to(scheduler_directory): path.read_bytes()
                          for path in scheduler_directory.rglob("*.json")}
    handoff = refreshed["scheduler_handoff"]
    assert handoff["original_settlement_identity"] == identity
    assert handoff["read_only"] and handoff["inside_agent_settlement"] is False
    observe = shlex.split(handoff["command"])
    assert "--turn-instance-id" not in observe
    rc, quiet = _local_cli(registry, runtime, *observe[observe.index("quota"):])
    assert rc == 0, quiet
    assert quiet["scheduler_handoff"] == {
        "original_settlement_identity": identity, "read_only": True,
    }
    rc, unknown_origin = _local_cli(registry, runtime, *observation_args[:-1], "unadmitted-turn")
    assert rc == 1 and unknown_origin["ok"] is False, unknown_origin
    assert "scheduler_handoff" not in unknown_origin
    assert quiet["interaction_contract"]["agent_channel"]["must_attempt"] is False
    assert quiet["scheduler_hint"]["cadence_class"] == "monitor_wait"
    assert quiet["scheduler_hint"]["app_automation"] == {
        "applicability": "applicable", "host_surface": "codex_app",
        "recommended_interval_minutes": 15, "recommended_rrule": "FREQ=MINUTELY;INTERVAL=15",
    }
    assert rollout_path.read_bytes() == settled_rollout
    assert state.read_bytes() == settled_state
    for action in followups.values():
        # The original native command remains the latest receipt. Its
        # verified closeout retires the target before another guard runs.
        args = action[action.index("quota"):]
        rc, late = cli(registry, runtime, *args)
        assert rc != 0, late
        assert late["reason_code"] == "heartbeat_replan_already_settled", late
        assert late["scheduler_commit"]["status"] == "conflict"
        assert late["appended"] is False and late["registry_mutated"] is False
        assert state.read_bytes() == settled_state
    assert {path.relative_to(scheduler_directory): path.read_bytes()
            for path in scheduler_directory.rglob("*.json")} == retained_scheduler
    rc, replay = _replay_cli(
        registry, runtime, tmp_path, monkeypatch, *refresh_args, "--settle-turn", "--settlement-receipt",
    )
    assert rc == 0 and replay["appended"] is False, replay
    assert replay["settlement_progress"]["state"] == "settled"
    assert replay["settlement_identity"] == identity
    assert replay["scheduler_handoff"] == handoff
    rc, spent = cli(registry, runtime, "quota", "spend-slot", "--execute", "--goal-id", GOAL,
                    "--agent-id", AGENT, "--replan-obligation-id", obligation, "--turn-instance-id", turn)
    assert rc == 0 and spent["appended"] is False, spent
    rc, settled = cli(registry, runtime, *heartbeat, turn)
    assert rc == 0 and settled["effective_action"] == "heartbeat_settled_skip", settled
    rc, later = _local_cli(registry, runtime, *heartbeat, "after-blocked-review")
    assert rc == 0, later
    assert (later.get("autonomous_replan_obligation") or {}).get("obligation_id") != obligation
    assert later["interaction_contract"]["agent_channel"]["must_attempt"] is False
    rc, after = _local_cli(registry, runtime, "todo", "list", "--goal-id", GOAL)
    assert rc == 0, after
    if historical_gap:
        assert after["agent_todos"]["completed_without_successor_count"] == 1
        assert next(row for row in after["todos"] if row["todo_id"] == "todo_peer_work")["claimed_by"] == "peer-worker"
    for original in before["todos"]:
        current = next(row for row in after["todos"] if row["todo_id"] == original["todo_id"])
        for field in ("status", "text", "claimed_by", "resume_when", "consecutive_no_change",
                      "result_hash", "material_change_generation", "next_due_at"):
            assert current.get(field) == original.get(field)
    runs = [json.loads(line) for line in (runtime / f"goals/{GOAL}/runs/index.jsonl").read_text().splitlines()]
    assert not any(run.get("quota_event") for run in runs)
    # A quiet guard may record host liveness under a historical monitor-run
    # classification. Only a committed poll is an observation of the source.
    events = [json.loads(line) for line in (runtime / f"goals/{GOAL}/rollout-event-log.jsonl").read_text().splitlines()]
    assert not any(event.get("event_kind") in ("quota_monitor_poll", "quota_spend") for event in events)
    assert not any(event.get("event_kind") in ("scheduler_ack", "scheduler_failure") for event in events)

    # Exercise the existing host-match writer against an isolated host. The
    # host fixture supplies only the RRULE readback, never quota or scheduler state.
    codex_home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    automation = codex_home / "automations" / "fixture" / "automation.toml"
    automation.parent.mkdir(parents=True)
    host = (
        'version = 1\nid = "fixture"\nkind = "heartbeat"\nname = "Scheduler fixture"\n'
        f'prompt = "Advance `{GOAL}` from active state. Agent: `{AGENT}`."\n'
        'status = "ACTIVE"\ntarget_thread_id = "fixture-thread"\n'
    )
    automation.write_text(host + 'rrule = "FREQ=MINUTELY;INTERVAL=3"\n', encoding="utf-8")
    rc, live = cli(registry, runtime, "quota", "should-run", "--codex-app", "--dry-run",
                   "--goal-id", GOAL, "--agent-id", AGENT)
    assert rc == 0, live
    host_plan = live["scheduler_hint"]["app_automation"]["ack_hint"]["args"]
    applied = host_plan["applied_rrule"]
    assert applied == quiet["scheduler_hint"]["app_automation"]["recommended_rrule"]
    ack_args = (
        "quota", "scheduler-ack-current", "--codex-app", "--goal-id", GOAL, "--agent-id", AGENT,
        "--applied-rrule", applied, "--host-match-observed", "--reset-token", host_plan["reset_token"],
        "--identity-signature", host_plan["identity_signature"], "--execute",
    )
    before_ack = rollout_path.read_bytes()
    rc, mismatched = cli(registry, runtime, *ack_args)
    assert rc == 1 and mismatched.get("scheduler_state_mutated") is not True, mismatched
    assert rollout_path.read_bytes() == before_ack

    automation.write_text(host + f'rrule = "{applied}"\n', encoding="utf-8")
    rc, matching = cli(registry, runtime, *ack_args)
    assert rc == 0 and matching["scheduler_commit"]["status"] == "written", matching
    state_path = Path(matching["scheduler_commit"]["path"])
    assert state_path.is_relative_to(runtime)
    after_ack = state_path.read_bytes()
    rc, matched_again = cli(registry, runtime, *ack_args)
    assert rc == 0, matched_again
    assert state_path.read_bytes() == after_ack
    assert rollout_path.read_bytes() == before_ack

    rc, added = cli(registry, runtime, "todo", "add", "--goal-id", GOAL, "--role", "agent",
                    "--claimed-by", AGENT, "--text", "Validate independent public evidence.",
                    "--task-class", "advancement_task", "--action-kind", "validate", "--execute")
    assert rc == 0 and added["added"] is True, added
    new_work_rollout = rollout_path.read_bytes()
    rc, ready = _local_cli(registry, runtime, *observe[observe.index("quota"):])
    assert rc == 0, ready
    assert ready["interaction_contract"]["agent_channel"]["must_attempt"] is True
    assert ready["selected_todo"]["todo_id"] == added["todo_id"]
    assert ready["scheduler_handoff"] == quiet["scheduler_handoff"]
    assert ready["scheduler_hint"]["app_automation"]["recommended_interval_minutes"] == 3
    rc, superseded_plan = cli(registry, runtime, *ack_args)
    assert rc == 1 and superseded_plan.get("scheduler_state_mutated") is not True, superseded_plan
    assert state_path.read_bytes() == after_ack
    assert rollout_path.read_bytes() == new_work_rollout
    rc, independent = cli(registry, runtime, *heartbeat, "independent-after-review")
    assert rc == 0, independent
    assert independent["selected_todo"]["todo_id"] == added["todo_id"]
    assert independent["interaction_contract"]["agent_channel"]["must_attempt"] is True

    # New work must not replace the settled Turn's identity or authorize a debit.
    admitted_rollout = rollout_path.read_bytes()
    rc, original = cli(registry, runtime, *heartbeat, turn)
    assert rc == 0 and original["effective_action"] == "heartbeat_settled_skip", original
    assert original["heartbeat_receipt"]["settlement_identity"] == identity
    assert original["interaction_contract"]["agent_channel"]["must_attempt"] is False
    assert rollout_path.read_bytes() == admitted_rollout


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("recovery", ["composed_closeout", "invalidated_successor", "legacy_receipt"])
def test_exact_delegation_review_authorizes_successor_and_uses_current_proof(
    tmp_path, isolated_effect, provider, recovery,
):
    from loopx.control_plane.collaboration.peers import request
    from loopx.control_plane.quota.settlement import read_heartbeat_settlement

    registry, runtime, state = fixture(tmp_path, with_vision=False)
    peer = "agent-peer"
    config = json.loads(registry.read_text())
    config["goals"][0]["coordination"]["registered_agents"].append(peer)
    registry.write_text(json.dumps(config))
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)

    def call(*args, expected_code=0):
        code, payload = cli(registry, runtime, *args)
        assert code == expected_code, payload
        return payload

    scope = ("--goal-id", GOAL, "--agent-id", AGENT)
    guard = ("quota", "should-run", "--codex-app", "--context-delivery", "off", *scope, "--turn-instance-id")
    incoming = request(runtime, registry, GOAL, peer, AGENT, "verify-incoming-artifact", {
        "schema_version": "collaboration_brief_v0",
        "purpose": "Verify a newly available artifact.",
        "context": "One scoped source is available for independent verification.",
        "constraints": [], "inputs": [], "acceptance": ["Check the artifact."],
        "return_requirement": "Return the independent result.",
    })
    assert incoming["ok"]
    subject = (*scope, "--request-id", incoming["request_id"])
    turn = "exact-incoming-review"
    original = call(*guard, turn)
    original_head = original["heartbeat_receipt"]
    identity = original_head["settlement_identity"]
    witness = incoming["request_id"] + ":1"
    assert original["autonomous_replan_obligation"]["triggers"][0]["frontier_revision"] == witness
    # Pin what the current writer persists. Replay a synthetic pre-upgrade
    # event through the same CLI and storage paths as a freshly admitted Turn.
    log_path = runtime / "goals" / GOAL / "rollout-event-log.jsonl"
    events = [json.loads(row) for row in log_path.read_text().splitlines()]
    admissions = [event["details"] for event in events
                  if event["event_kind"] == "quota_should_run" and event["run_id"] == turn]
    assert len(admissions) == 1
    details = admissions[0]
    assert details["semantic_replan_review_trigger_checkpoints"] == f"unlinked_incoming_delegation:{witness}"
    assert "semantic_replan_review_frontier_revision" not in details
    if recovery == "legacy_receipt":
        del details["semantic_replan_review_trigger_checkpoints"]
        details["semantic_replan_review_frontier_revision"] = witness
        log_path.write_text("".join(json.dumps(event) + "\n" for event in events))
    receipt = read_heartbeat_settlement(
        runtime, goal_id=GOAL, agent_id=AGENT, todo_id=None, turn_instance_id=turn,
        resolve_original_binding=True, registry_path=registry,
    )
    assert receipt is not None
    source = (receipt.semantic_replan_guard or {})["selected_review_source"]

    call("manager-inbox", "read", *subject)
    call("manager-inbox", "acknowledge", *subject, "--decision", "adopt", "--reason", "Evidence is available.")
    create = ("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
              "--text", "Verify an incoming artifact", "--task-class", "advancement_task",
              "--action-kind", "validate", "--target-key", "incoming-artifact",
              "--operation-id", "verify-guarded-incoming-artifact",
              "--replan-obligation-id", identity["replan_obligation_id"])
    refused = call(*create, "--turn-instance-id", "unadmitted-turn", expected_code=1)
    assert refused.get("todo_id") is None
    assert source["trigger_checkpoints"] == f"unlinked_incoming_delegation:{witness}"
    successor = call(*create, "--turn-instance-id", turn)
    assert successor["settlement_identity"] == identity
    assert successor["replan_transition"]["outcome"] == "new_runnable_successor"
    call("manager-inbox", "link", *subject, "--related-todo-id", successor["todo_id"])
    repeated = call(*create, "--turn-instance-id", turn, expected_code=1)
    assert repeated.get("todo_id") is None
    resumed = call(*guard, turn)
    assert resumed["heartbeat_receipt"]["settlement_identity"] == identity
    packet = resumed["replan_action_packet"]
    assert packet["settlement_only"] and packet["successor_todo_id"] == successor["todo_id"]
    assert packet["semantic_delta"]["trigger_checkpoints"] == [
        {"kind": "unlinked_incoming_delegation", "frontier_revision": witness},
    ]
    plan = successor["settlement_plan"]
    assert plan["identity"] == identity
    step = next(row for row in plan["ordered_steps"] if row["kind"] == "durable_writeback")
    template = shlex.split(step["command_template"])
    args = template[template.index("refresh-state"):]
    replacements = {"<validated_progress>": "incoming-delegation-successor",
                    "<scale>": "single_surface", "<outcome>": "outcome_progress"}
    write = [replacements.get(arg, arg) for arg in args] + ["--no-global-sync", "--suppress-external-sinks"]
    if recovery == "invalidated_successor":
        call("todo", "update", *scope, "--todo-id", successor["todo_id"],
             "--status", "deferred", "--resume-when", "resume_at:2099-02-01T00:00:00Z")
        refused = call(*write, expected_code=1)
        assert refused.get("appended") is not True
        fresh = call(*guard, turn)
        assert fresh["heartbeat_receipt"]["settlement_identity"] == identity
        assert not fresh["replan_action_packet"].get("settlement_only")
    else:
        settled = call(*write)
        assert settled["settlement_identity"] == identity
        assert settled["settlement_progress"]["state"] == "settled"
        assert settled["autonomous_replan_ack"]["semantic_delta"]["successor_todo_id"] == successor["todo_id"]
        next_work = call(*guard, "execute-incoming-artifact")
        assert next_work["effective_action"] == "normal_run"
        assert next_work["selected_todo"]["todo_id"] == successor["todo_id"]
        deferred = call("todo", "list", "--goal-id", GOAL, "--todo-id", TODO)
        assert deferred["todo"]["status"] == "deferred" and deferred["todo"]["resume_when"] == FUTURE
    rows = (runtime / "goals" / GOAL / "rollout-event-log.jsonl").read_text().splitlines()
    assert sum(json.loads(row)["event_kind"] == "quota_spend" for row in rows) == (
        0 if recovery == "invalidated_successor" else 1
    )

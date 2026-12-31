"""A bounded display must not strand an admitted lifecycle recovery."""
from __future__ import annotations

import json
import shlex
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from loopx.control_plane.quota.turn_envelope import build_turn_envelope
from test_replan_successor_guard_reentry import AGENT, GOAL, _fixture, _guard

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")


@pytest.mark.parametrize(
    ("new_work", "provider", "later_user_gate", "large_history"),
    [
        # bound_before_closeout returns before later_user_gate / large_history apply.
        ("bound_before_closeout", "file", False, False),
        ("bound_before_closeout", "sqlite", False, False),
        ("before_closeout", "file", False, False),
        ("before_closeout", "sqlite", True, False),
        ("before_closeout", "file", False, True),
        ("before_closeout", "sqlite", False, True),
        ("after_closeout", "file", True, False),
        ("after_closeout", "sqlite", False, False),
        ("after_closeout", "file", False, True),
        ("after_closeout", "sqlite", True, True),
    ],
)
def test_hidden_completed_source_recovers_its_original_guard_after_new_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, later_user_gate: bool,
    large_history: bool, new_work: str,
) -> None:
    original_id = "todo_original_lifecycle"
    completion_key = "local_completion_" + sha256(
        f"loopx-local-todo-completion-v0\0{GOAL}\0{original_id}".encode()
    ).hexdigest()[:32]
    completed = {
        "schema_version": "todo_item_v0", "archive_state": "active", "source_section": "Agent Todo",
        "todo_id": original_id, "role": "agent", "index": 1,
        "text": "Record the independently accepted maintenance outcome.",
        "status": "done", "done": True, "task_class": "advancement_task",
        "claimed_by": AGENT, "last_actor_agent_id": AGENT,
        "note": "The finite maintenance outcome was independently accepted.",
        "evidence": "evidence:original-maintenance",
        "completed_at": "2026-08-01T00:00:00Z", "updated_at": "2026-08-01T00:00:00Z",
        "completion_turn_key": completion_key, "completion_continuation": "active_goal",
    }
    # Enough newer terminal rows to move the original outside display budgets.
    recent = [{**completed, "todo_id": f"todo_later_{i}", "index": i + 2,
        "text": f"Accepted independent source {i}.", "no_followup": True,
        "note": "Synthetic retained evidence. " + ("x" * 96_000 if large_history else ""),
        "completion_continuation": "no_followup", "completion_turn_key": f"later-{i}",
        "completed_at": "2026-08-02T00:00:00Z", "updated_at": "2026-08-02T00:00:00Z"}
        for i in range(24)]
    watch = {"schema_version": "todo_item_v0", "archive_state": "active", "source_section": "Agent Todo",
        "todo_id": "todo_future_watch", "role": "agent", "index": 30,
        "text": "Observe the pending independent source.", "status": "open", "done": False,
        "task_class": "continuous_monitor", "claimed_by": AGENT,
        "action_kind": "monitor", "target_key": "independent-source",
        "cadence": "30m", "next_due_at": "2099-01-01T00:00:00Z",
        "expires_at": "2099-01-02T00:00:00Z"}
    source_call, runtime, index = _fixture(tmp_path, monkeypatch, provider,
        initial_todos=[completed, *recent, watch])

    def call(*args, **kwargs):
        # This test inspects the explicit inline CLI contract, as does the
        # affected context-off worker. Progressive reader coverage is separate.
        return source_call(*args, *(["--context-delivery", "off"]
            if "should-run" in args else []), **kwargs)

    index.write_text("")
    turn = "turn-admitted-lifecycle-recovery"
    admitted = _guard(call, turn)
    identity = admitted["heartbeat_receipt"]["settlement_identity"]
    obligation = admitted["autonomous_replan_obligation"]
    assert obligation["resolution_mode"] == "todo_lifecycle_settlement"
    assert [row["todo_id"] for row in obligation["triggers"]] == [original_id]
    # Follow the public recovery command, rather than supplying the missing
    # identity by hand. The completed Todo's identity belongs to an older Turn.
    reentry = shlex.split(admitted["interaction_contract"]["cli_channel"]["next_cli_actions"][-1])
    assert reentry[reentry.index("--turn-instance-id") + 1] == turn
    assert reentry[reentry.index("--registry") + 1] == str(tmp_path / "registry.json")
    assert reentry[reentry.index("--runtime-root") + 1] == str(runtime)
    assert "--codex-app" in reentry
    assert "--completion-identity-key" not in reentry

    # Independent new work cannot discharge the admitted lifecycle.
    def add_work():
        return call("todo", "add", "--goal-id", GOAL, "--role", "agent",
        "--claimed-by", AGENT, "--text", "Validate the newly requested independent source.",
        "--task-class", "advancement_task", "--action-kind", "validate",
        "--target-key", "new-independent-source",
        *(["--replan-obligation-id", obligation["obligation_id"]]
          if new_work == "bound_before_closeout" else []))
    later = None
    if new_work == "bound_before_closeout":
        later = add_work()
        assert later["replan_transition"]["recorded"] is True
        assert later["replan_transition"]["outcome"] == "new_runnable_successor"
        pending = _guard(call, turn)
        assert pending["heartbeat_receipt"]["settlement_identity"] == identity
        assert pending.get("selected_todo") is None
        assert pending["autonomous_replan_obligation"]["resolution_mode"] == "receipt_bound_replan_settlement"
        assert pending["replan_action_packet"]["decision"] == "successor_transition_recorded"
        assert pending["replan_action_packet"]["successor_todo_id"] == later["todo_id"]
        denied = call("quota", "spend-slot", "--goal-id", GOAL, "--agent-id", AGENT,
            "--codex-app", "--turn-instance-id", turn, "--replan-obligation-id",
            obligation["obligation_id"], "--source", "heartbeat", "--execute", expected_code=1)
        assert denied.get("appended") is not True
        actions = pending["interaction_contract"]["cli_channel"]["next_cli_actions"]
        refreshed = call(*shlex.split(actions[0])[1:], "--no-global-sync", "--suppress-external-sinks")
        assert refreshed["settlement_progress"]["state"] == "spend_required"
        assert call(*shlex.split(actions[1])[1:])["settlement_progress"]["state"] == "settled"
        assert call(*shlex.split(actions[1])[1:])["appended"] is False
        assert call("todo", "list", "--goal-id", GOAL, "--todo-id", later["todo_id"])["todo"]["status"] == "open"
        return
    if new_work == "before_closeout":
        later = add_work()
        for _ in range(2):
            pending = _guard(call, turn)
            assert pending["heartbeat_receipt"]["settlement_identity"] == identity
            assert pending.get("selected_todo") is None
            assert pending["autonomous_replan_obligation"]["resolution_mode"] == "todo_lifecycle_settlement"
            assert pending["autonomous_replan_obligation"]["triggers"] == obligation["triggers"]
        denied = call("quota", "spend-slot", "--goal-id", GOAL, "--agent-id", AGENT,
            "--codex-app", "--turn-instance-id", turn, "--replan-obligation-id",
            obligation["obligation_id"], "--source", "heartbeat", "--execute", expected_code=1)
        assert denied.get("appended") is not True
        rejected = call("refresh-state", "--goal-id", GOAL, "--agent-id", AGENT,
            "--turn-instance-id", turn, "--replan-obligation-id", obligation["obligation_id"],
            "--classification", "pending_lifecycle_review", "--delivery-batch-scale", "single_surface",
            "--delivery-outcome", "outcome_progress", "--vision-unchanged-reason",
            "Independent work exists but the original lifecycle is still pending.",
            "--no-global-sync", "--suppress-external-sinks", expected_code=1)
        assert rejected.get("ok") is not True

    # Execute the guard's conditional closeout with the original identity.
    action = admitted["interaction_contract"]["cli_channel"]["next_cli_actions"][0]
    closeout = shlex.split(action.partition(": ")[2])
    assert closeout[closeout.index("--todo-id") + 1] == original_id
    assert closeout[closeout.index("--completion-identity-key") + 1] == completion_key
    closed = call(*closeout[1:])
    assert closed["completion_recovery"] == "lifecycle_reentry_terminal_closeout"
    saved = call("todo", "list", "--goal-id", GOAL, "--todo-id", original_id)["todo"]
    assert saved["note"] == completed["note"]
    assert saved["evidence"] == completed["evidence"]
    if later is None:
        later = add_work()
    user_gate = None
    if later_user_gate:
        user_gate = call("todo", "add", "--goal-id", GOAL, "--role", "user",
            "--agent-id", AGENT, "--task-class", "user_gate", "--global-gate",
            "--text", "Authorize the separate newly requested source.")

    recovered = call(*reentry[1:])
    assert recovered["heartbeat_receipt"]["settlement_identity"] == identity
    assert recovered.get("selected_todo") is None
    assert recovered["autonomous_replan_obligation"]["resolution_mode"] == "receipt_bound_replan_settlement"
    assert recovered["replan_action_packet"]["decision"] == "vision_outcome_checkpoint_required"
    assert recovered["replan_action_packet"]["semantic_delta"] is None
    if large_history:
        assert len(json.dumps(recent).encode()) > 2 * 1024 * 1024
    denied = call("quota", "spend-slot", "--goal-id", GOAL, "--agent-id", AGENT,
        "--codex-app", "--turn-instance-id", turn, "--replan-obligation-id",
        obligation["obligation_id"], "--source", "heartbeat", "--execute", expected_code=1)
    assert denied.get("appended") is not True

    packet = recovered["replan_action_packet"]
    assert "agent_vision.stride_decision" in packet["writeback_contract"]["required_fields"]
    stride = packet["stride_control"]["minimal_example"]
    assert stride["reference_obligation_id"] == obligation["obligation_id"]
    assert stride["reference_context_id"] == recovered["autonomous_replan_obligation"]["replan_context"]["context_id"]
    vision = tmp_path / "accepted-review.json"
    vision.write_text(json.dumps({"schema_version": "goal_vision_replan_contract_v0",
        "state": "vision_patch_proposed", "vision_patch": {
            "acceptance_summary": "Finite maintenance is verified; the independent new source remains open."},
        "stride_decision": stride,
        "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "continue",
            "prior_assumption": "Finite maintenance needed a terminal disposition.",
            "observed_reality": "Its original outcome and no-follow-up were verified; new work remains independent.",
            "retained": ["The newly requested source requires its own admission."],
            "evidence_refs": ["evidence:accepted-maintenance"]}}))
    refreshed = call("refresh-state", "--goal-id", GOAL, "--agent-id", AGENT,
        "--turn-instance-id", turn, "--replan-obligation-id", obligation["obligation_id"],
        "--classification", "verified_lifecycle_outcome", "--delivery-batch-scale", "single_surface",
        "--delivery-outcome", "outcome_progress", "--agent-vision-json", str(vision),
        "--no-global-sync", "--suppress-external-sinks")
    assert refreshed["settlement_progress"]["state"] == "spend_required"
    spend = ("quota", "spend-slot", "--goal-id", GOAL, "--agent-id", AGENT,
        "--codex-app", "--turn-instance-id", turn, "--replan-obligation-id",
        obligation["obligation_id"], "--source", "heartbeat", "--execute")
    assert call(*spend)["settlement_progress"]["state"] == "settled"
    assert call(*spend)["appended"] is False
    assert call("todo", "list", "--goal-id", GOAL, "--todo-id", later["todo_id"])["todo"]["status"] == "open"
    if user_gate:
        assert call("todo", "list", "--goal-id", GOAL, "--todo-id", user_gate["todo_id"])["todo"]["status"] == "open"
        fresh = _guard(call, "turn-independent-source-after-lifecycle")
        interaction = fresh["interaction_contract"]
        assert interaction["agent_channel"]["delivery_allowed"] is False
        assert interaction["agent_channel"]["must_attempt"] is False
        assert interaction["response_plan"]["decision"] == "ask_user"
    assert len([row for row in index.read_text().splitlines()
        if json.loads(row).get("classification") == "quota_slot_spent"]) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("delivery", ["auto", "off"])
def test_native_cli_context_exposes_the_same_bound_lifecycle_reentry(
    tmp_path, monkeypatch, provider, delivery,
):
    completed = {"schema_version": "todo_item_v0", "archive_state": "active",
        "source_section": "Agent Todo", "todo_id": "todo_completed", "role": "agent", "index": 1,
        "text": "Deliver the accepted finite source audit.", "status": "done", "done": True,
        "task_class": "advancement_task", "claimed_by": AGENT, "last_actor_agent_id": AGENT,
        "completed_at": "2026-08-01T00:00:00Z", "updated_at": "2026-08-01T00:00:00Z",
        "completion_continuation": "active_goal"}
    call, _, index = _fixture(tmp_path, monkeypatch, provider, initial_todos=[completed])
    index.write_text("")
    turn = "turn-captured-lifecycle"
    entry = call("quota", "should-run", "--runtime-profile", "generic_cli", "--goal-id", GOAL,
        "--agent-id", AGENT, "--turn-instance-id", turn, "--context-delivery", delivery,
        "--decision-output-dir", str(tmp_path / "capture"))
    if delivery == "auto":
        assert entry["schema_version"] == "context_capture_navigation_v1"
        selected = call("quota", "context-read", "--reference-file", entry["recovery"]["reference_file"],
            "--select", "/interaction_contract/cli_channel/next_cli_actions", "--page-bytes", "8000")
        assert selected["eof"] is True
        selected_actions = json.loads(selected["content"])["selections"][0]["value"]
        full_page = call("quota", "context-read", "--reference-file", entry["recovery"]["reference_file"],
            "--page-bytes", "64000", "--max-page-output-bytes", "64000")
        assert full_page["eof"] is True
        projected = json.loads(full_page["content"])
        assert projected["interaction_contract"]["cli_channel"]["next_cli_actions"] == selected_actions
    else:
        projected = entry
    writer_command = build_turn_envelope(projected)["replan_action_packet"]["writeback"]
    result = subprocess.run(shlex.split(writer_command), capture_output=True, text=True, check=True)
    writer = json.loads(result.stdout)
    actions = writer["writeback"]["next_cli_actions"]
    guard = shlex.split(actions[-1])
    assert guard[guard.index("--turn-instance-id") + 1] == turn
    assert guard[guard.index("--runtime-profile") + 1] == "generic_cli"
    assert guard[guard.index("--registry") + 1] == str(tmp_path / "registry.json")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_successor_replan_turn_rejects_turn_scoped_completion_and_recovers_historical_reentry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    from loopx.rollout_event_log import append_rollout_event, build_rollout_event, rollout_event_log_path

    # Part 1: A new Turn-scoped completion under successor_replan_required
    # (delivery_allowed=false) must fail closed instead of binding
    # completion_turn_key to a non-closeout Turn.
    due_todo_id = "todo_due_replan_guard"
    due_todo = {
        "schema_version": "todo_item_v0", "archive_state": "active",
        "source_section": "Agent Todo", "todo_id": due_todo_id, "role": "agent", "index": 1,
        "text": "Review matured deferred work before delivery.", "status": "deferred", "done": False,
        "task_class": "advancement_task", "claimed_by": AGENT, "last_actor_agent_id": AGENT,
        "resume_when": "resume_at:2000-01-01T00:00:00Z",
    }
    upstream_dir = tmp_path / "upstream"
    upstream_dir.mkdir()
    call_new, runtime_new, _ = _fixture(
        upstream_dir, monkeypatch, provider, initial_todos=[due_todo],
    )
    turn_new = "turn-successor-replan-block"
    admitted = _guard(call_new, turn_new)
    assert admitted["effective_action"] == "successor_replan_required"
    assert admitted["normal_delivery_allowed"] is False
    blocked = call_new(
        "todo", "complete", "--goal-id", GOAL, "--todo-id", due_todo_id,
        "--agent-id", AGENT, "--turn-instance-id", turn_new,
        "--evidence", "Attempted direct completion without requalifying the Turn.",
        expected_code=1,
    )
    assert blocked["ok"] is False
    assert blocked["settlement_blocked_completion"] is True
    assert "successor_replan_required" in blocked["error"]
    assert call_new("todo", "list", "--goal-id", GOAL, "--todo-id", due_todo_id)["todo"]["status"] == "deferred"

    # Part 2: An already-committed historical Todo completed under a
    # successor_replan_required (closeout_required=false) Turn can still
    # finish lifecycle_reentry --no-follow-up without breaking normal spend gates.
    hist_id = "todo_historical_replan_done"
    hist_turn = "2026-12-08T10:08:33Z"
    hist_key = f"{GOAL}:{AGENT}:{hist_id}:{hist_turn}"
    hist_todo = {
        "schema_version": "todo_item_v0", "archive_state": "active",
        "source_section": "Agent Todo", "todo_id": hist_id, "role": "agent", "index": 1,
        "text": "Previously completed under non-closeout successor_replan_required.",
        "status": "done", "done": True, "task_class": "advancement_task",
        "claimed_by": AGENT, "last_actor_agent_id": AGENT,
        "note": "Historical outcome already accepted.",
        "completed_at": "2026-12-08T10:12:54Z", "updated_at": "2026-12-08T10:12:54Z",
        "completion_turn_key": hist_key, "completion_continuation": "active_goal",
    }
    historical_dir = tmp_path / "historical"
    historical_dir.mkdir()
    call_hist, runtime_hist, _ = _fixture(
        historical_dir, monkeypatch, provider, initial_todos=[hist_todo],
    )
    log_path = rollout_event_log_path(runtime_hist, GOAL)
    append_rollout_event(log_path, build_rollout_event(
        goal_id=GOAL, event_kind="quota_should_run", agent_id=AGENT,
        run_id=hist_turn, status="successor_replan_required",
        summary="historical non-closeout successor replan",
        details={
            "ok": True, "should_run": True, "must_attempt_work": True,
            "delivery_allowed": False, "closeout_required": False,
            "quiet_noop_allowed": False, "interaction_mode": "successor_replan_required",
            "todo_id": hist_id, "selected_todo_id": hist_id,
            "turn_instance_id": hist_turn, "settlement_effect_id": hist_key,
        },
    ))
    append_rollout_event(log_path, build_rollout_event(
        goal_id=GOAL, event_kind="todo_complete", agent_id=AGENT,
        todo_id=hist_id, run_id=hist_turn, status="done",
        summary=f"todo complete recorded for {hist_id}",
        details={
            "command": "todo", "todo_command": "complete", "role": "agent",
            "changed": True, "no_followup": False,
            "completion_continuation": "active_goal", "settlement_effect_id": hist_key,
        },
    ))
    closed = call_hist(
        "todo", "complete", "--goal-id", GOAL, "--todo-id", hist_id,
        "--agent-id", AGENT, "--completion-identity-key", hist_key,
        "--no-follow-up",
    )
    assert closed["ok"] is True, closed
    assert closed["completion_continuation"] == "no_followup"
    assert closed["completion_recovery"] == "lifecycle_reentry_terminal_closeout"
    assert closed["settlement_identity"]["effect_id"] == hist_key

    # Part 3: A normal delivery Turn without writeback/spend receipts still
    # fails closed on lifecycle_reentry --no-follow-up.
    normal_id = "todo_normal_unsettled_done"
    normal_turn = "2026-12-08T11:00:00Z"
    normal_key = f"{GOAL}:{AGENT}:{normal_id}:{normal_turn}"
    normal_todo = {
        **hist_todo,
        "todo_id": normal_id,
        "text": "Normal delivery completion missing writeback and spend.",
        "completion_turn_key": normal_key,
    }
    normal_dir = tmp_path / "normal_unsettled"
    normal_dir.mkdir()
    call_normal, runtime_normal, _ = _fixture(
        normal_dir, monkeypatch, provider, initial_todos=[normal_todo],
    )
    normal_log = rollout_event_log_path(runtime_normal, GOAL)
    append_rollout_event(normal_log, build_rollout_event(
        goal_id=GOAL, event_kind="quota_should_run", agent_id=AGENT,
        run_id=normal_turn, status="normal_run",
        summary="normal delivery admission",
        details={
            "ok": True, "should_run": True, "must_attempt_work": True,
            "delivery_allowed": True, "closeout_required": True,
            "quiet_noop_allowed": False, "interaction_mode": "bounded_delivery",
            "todo_id": normal_id, "selected_todo_id": normal_id,
            "turn_instance_id": normal_turn, "settlement_effect_id": normal_key,
        },
    ))
    append_rollout_event(normal_log, build_rollout_event(
        goal_id=GOAL, event_kind="todo_complete", agent_id=AGENT,
        todo_id=normal_id, run_id=normal_turn, status="done",
        summary=f"todo complete recorded for {normal_id}",
        details={
            "command": "todo", "todo_command": "complete", "role": "agent",
            "changed": True, "no_followup": False,
            "completion_continuation": "active_goal", "settlement_effect_id": normal_key,
        },
    ))
    denied = call_normal(
        "todo", "complete", "--goal-id", GOAL, "--todo-id", normal_id,
        "--agent-id", AGENT, "--completion-identity-key", normal_key,
        "--no-follow-up",
        expected_code=1,
    )
    assert denied["ok"] is False
    assert "matching writeback and quota spend receipts" in str(denied.get("error") or "")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_due_deferred_supersede_settles_original_turn_without_execution_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    original_id = "todo_due_terminal_replan"
    successor_id = "todo_successor_future_monitor"
    turn = "turn-due-terminal-replan"
    todo = {
        "schema_version": "todo_item_v0", "archive_state": "active",
        "source_section": "Agent Todo", "role": "agent", "claimed_by": AGENT,
        "last_actor_agent_id": AGENT, "done": False,
    }
    call, _, _ = _fixture(
        tmp_path, monkeypatch, provider, handoff_mode="hard_lease",
        initial_todos=[
            {**todo, "todo_id": original_id, "index": 1, "status": "deferred",
             "text": "Review the published changes once the dependency is released.",
             "task_class": "advancement_task", "priority": "P1",
             "resume_when": "resume_at:2000-01-01T00:00:00Z"},
            {**todo, "todo_id": successor_id, "index": 2, "status": "open",
             "text": "Observe the future review window.", "task_class": "continuous_monitor",
             "action_kind": "monitor", "target_key": "future-review-window", "cadence": "1h",
             "next_due_at": "2099-01-01T00:00:00Z", "expires_at": "2099-01-02T00:00:00Z"},
        ],
    )
    admitted = _guard(call, turn)
    assert admitted["effective_action"] == "successor_replan_required"
    assert admitted["normal_delivery_allowed"] is False
    identity = admitted["heartbeat_receipt"]["settlement_identity"]
    assert identity["todo_id"] == original_id
    binding = ("--goal-id", GOAL, "--agent-id", AGENT, "--todo-id", original_id,
               "--turn-instance-id", turn)
    retired = call("todo", "supersede", *binding, "--successor-todo-id", successor_id,
                   "--reason", "The original changes are already closed.")
    assert retired["superseded"] is True and retired["settlement_identity"] == identity
    assert retired["task_lease_fence"]["lease_fence"] == "not_required"
    replay = call("quota", "should-run", "--codex-app", *binding)
    assert replay["effective_action"] == "unsettled_host_turn_recovery"
    assert replay["heartbeat_receipt"]["settlement_identity"] == identity
    spend = ("quota", "spend-slot", *binding, "--slots", "1", "--source", "heartbeat", "--execute")
    refused = call(*spend, expected_code=1)
    assert refused.get("appended") is not True
    command = shlex.split(replay["interaction_contract"]["cli_channel"]["next_cli_actions"][0])
    index = command.index("refresh-state")
    closeout = tuple({"<validated_progress>": "retire_finished_review_batch",
                      "<scale>": "multi_surface",
                      "<outcome>": "outcome_progress"}.get(arg, arg) for arg in command[index:])
    result = call(*closeout, "--delivery-boundary", "semantic_closeout", "--vision-state", "active",
                  "--vision-summary", "Review current open changes.",
                  "--vision-acceptance", "Retired changes are tracked by the existing successor.",
                  "--no-global-sync", "--suppress-external-sinks")
    assert result["settlement_progress"]["state"] == "settled"
    repeated = call(*spend)
    assert repeated["appended"] is False
    after = call("quota", "should-run", "--codex-app", *binding)
    assert after["effective_action"] == "heartbeat_settled_skip"
    assert after["heartbeat_receipt"]["settlement_identity"] == identity
    assert call("todo", "list", "--goal-id", GOAL, "--todo-id", successor_id)["todo"]["status"] == "open"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_standalone_supersede_preserves_lifecycle_guard_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    call, _, index = _fixture(tmp_path, monkeypatch, provider, handoff_mode="hard_lease")
    index.write_text("")
    todo_id = call("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
                   "--text", "Validate the obsolete build.", "--task-class", "advancement_task",
                   "--action-kind", "validate")["todo_id"]
    scope = ("--goal-id", GOAL, "--agent-id", AGENT, "--todo-id", todo_id)
    claim = call("todo", "claim", *scope, "--claimed-by", AGENT)
    call("todo", "supersede", *scope, "--claim-operation-id", claim["claim_operation_id"],
         "--reason", "The build was withdrawn.")

    turn = "turn-review-retired-build"
    admitted = _guard(call, turn)
    actions = admitted["interaction_contract"]["cli_channel"]["next_cli_actions"]
    closeout = shlex.split(actions[0].partition(": ")[2])[1:]
    key_index = closeout.index("--completion-identity-key") + 1
    wrong = closeout.copy()
    wrong[key_index] = "local_completion_" + "0" * 32
    assert call(*wrong, expected_code=1)["ok"] is False
    assert call(*closeout)["completion_recovery"] == "lifecycle_reentry_terminal_closeout"
    recovered = call(*shlex.split(actions[-1])[1:], "--context-delivery", "off")
    assert recovered["heartbeat_receipt"]["settlement_identity"] == admitted["heartbeat_receipt"]["settlement_identity"]
    assert recovered["replan_action_packet"]["decision"] == "vision_outcome_checkpoint_required"
    saved = call("todo", "list", "--goal-id", GOAL, "--todo-id", todo_id)["todo"]
    assert saved["completion_turn_key"] == closeout[key_index]
    assert saved["note"] == "superseded" and saved["reason"] == "The build was withdrawn."
    assert not saved.get("evidence")
    assert not index.read_text()

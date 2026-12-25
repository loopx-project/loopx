"""Unit tests for the typed TS ManagedAttemptLedger state machine."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

REPO_ROOT = Path(__file__).resolve().parents[2]
LEDGER_TS = REPO_ROOT / "loopx" / "control_plane" / "collaboration" / "managed_attempt_ledger.ts"


def _run_node(script: str) -> dict:
    node = shutil.which("node") or "/opt/homebrew/opt/node@24/bin/node"
    proc = subprocess.run(
        [node, "--no-warnings", "--experimental-strip-types", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
        cwd=str(REPO_ROOT),
    )
    return json.loads(proc.stdout)


def test_managed_attempt_ledger_slot_parsing_ordinals_and_backoff() -> None:
    digest = "a" * 40
    script = f"""
import * as ledger from {json.dumps(LEDGER_TS.as_uri())};

const boundPrimary = ledger.parseManagedAttemptSlot("advancement.{digest}.progress.4", {{review: false, choices: false}});
const choicePrecommit = ledger.parseManagedAttemptSlot("advancement.choice.{digest}.progress.4.precommit-retry", {{review: false, choices: true}});
const choicePrecommitAdm = ledger.parseManagedAttemptSlot("advancement.choice.{digest}.progress.4.precommit-retry.admission-retry", {{review: false, choices: true}});
const choiceQuota2 = ledger.parseManagedAttemptSlot("advancement.choice.{digest}.progress.4.quota-retry.2", {{review: false, choices: true}});
const replanQuota1 = ledger.parseManagedAttemptSlot("replan.{digest}.quota-retry.1", {{review: true, choices: false}});
const mismatchChoice = ledger.parseManagedAttemptSlot("advancement.{digest}", {{review: false, choices: true}});
const invalidReviewChoices = ledger.parseManagedAttemptSlot("replan.{digest}", {{review: true, choices: true}});

const completedMicros = 1_700_000_000_000_000n;
const early = ledger.evaluateManagedRetryDelay(completedMicros, 1_700_000_030_000, 60, "advancement.{digest}.quota-retry.1");
const ready = ledger.evaluateManagedRetryDelay(completedMicros, 1_700_000_060_000, 60, "advancement.{digest}.quota-retry.1");

console.log(JSON.stringify({{
  boundPrimary,
  boundPrimaryAttempt: ledger.computeManagedQuotaAttempt(boundPrimary),
  boundPrimaryNext: ledger.nextManagedRetryOperation(boundPrimary),
  choicePrecommitStage: choicePrecommit.stage,
  choicePrecommitAttempt: ledger.computeManagedQuotaAttempt(choicePrecommit),
  choicePrecommitNext: ledger.nextManagedRetryOperation(choicePrecommit),
  choicePrecommitAdmStage: choicePrecommitAdm.stage,
  choicePrecommitAdmAttempt: ledger.computeManagedQuotaAttempt(choicePrecommitAdm),
  choicePrecommitAdmNext: ledger.nextManagedRetryOperation(choicePrecommitAdm),
  choiceQuota2Attempt: ledger.computeManagedQuotaAttempt(choiceQuota2),
  choiceQuota2Next: ledger.nextManagedRetryOperation(choiceQuota2),
  replanQuota1Attempt: ledger.computeManagedQuotaAttempt(replanQuota1),
  replanQuota1Next: ledger.nextManagedRetryOperation(replanQuota1),
  mismatchChoice,
  invalidReviewChoices,
  backoffs: [1, 2, 3, 4, 7, 12].map(n => ledger.managedTransientBackoffSeconds(n)),
  early,
  ready,
}}));
"""
    out = _run_node(script)
    assert out["boundPrimary"]["stage"] == "primary"
    assert out["boundPrimary"]["is_primary"] is True
    assert out["boundPrimaryAttempt"] == 1
    assert out["boundPrimaryNext"] == f"advancement.{digest}.progress.4.precommit-retry"

    assert out["choicePrecommitStage"] == "precommit_retry"
    assert out["choicePrecommitAttempt"] == 2
    assert out["choicePrecommitNext"] == f"advancement.choice.{digest}.progress.4.quota-retry.1"

    assert out["choicePrecommitAdmStage"] == "precommit_admission_retry"
    assert out["choicePrecommitAdmAttempt"] == 3
    assert out["choicePrecommitAdmNext"] == f"advancement.choice.{digest}.progress.4.quota-retry.1"

    assert out["choiceQuota2Attempt"] == 4
    assert out["choiceQuota2Next"] == f"advancement.choice.{digest}.progress.4.quota-retry.3"

    assert out["replanQuota1Attempt"] == 2
    assert out["replanQuota1Next"] == f"replan.{digest}.quota-retry.2"

    assert out["mismatchChoice"] is None
    assert out["invalidReviewChoices"] is None
    assert out["backoffs"] == [60, 120, 240, 480, 3600, 3600]
    assert out["early"] == {"retry_allowed": False, "next_eligible_at_ms": 1_700_000_060_000}
    assert out["ready"] == {"retry_allowed": True, "retry_operation": f"advancement.{digest}.quota-retry.1"}


def test_managed_attempt_ledger_failure_predicates_and_negative_counterexamples() -> None:
    script = f"""
import * as ledger from {json.dumps(LEDGER_TS.as_uri())};

const preDispatchOk = ledger.isManagedPreDispatchFailure({{
  status: "failed", response: null, upstream_turn_id: null, delta_count: 0,
  first_event_at: null, error_code: "resume_failed",
}});
const preDispatchWithDelta = ledger.isManagedPreDispatchFailure({{
  status: "failed", response: null, upstream_turn_id: null, delta_count: 1,
  first_event_at: null, error_code: "resume_failed",
}});
const refusalOk = ledger.isManagedPreHostRefusalCode("lock_acquire_timeout");
const refusalBad = ledger.isManagedPreHostRefusalCode("quota_exhausted");
const rejectionBadAction = ledger.isManagedUnboundSelectionRejection({{
  selection_rejection: {{selected_todo_id: "t1", recovery_action: "stop"}},
}}, "t1");

console.log(JSON.stringify({{
  preDispatchOk,
  preDispatchWithDelta,
  refusalOk,
  refusalBad,
  rejectionBadAction,
}}));
"""
    out = _run_node(script)
    assert out == {
        "preDispatchOk": True,
        "preDispatchWithDelta": False,
        "refusalOk": True,
        "refusalBad": False,
        "rejectionBadAction": False,
    }


def test_managed_attempt_ledger_restart_and_prehost_recovery_and_no_spend_progress() -> None:
    digest = "b" * 40
    turn_key = "sha256:" + "c" * 64
    admission_ts = REPO_ROOT / "loopx" / "control_plane" / "collaboration" / "managed_session_admission.ts"
    scope_ts = REPO_ROOT / "loopx" / "control_plane" / "collaboration" / "conversation_scope.ts"
    progress_ts = REPO_ROOT / "loopx" / "control_plane" / "collaboration" / "managed_progress.ts"
    effect_ts = REPO_ROOT / "loopx" / "control_plane" / "effect_program.ts"
    script = f"""
import * as ledger from {json.dumps(LEDGER_TS.as_uri())};
import {{ admitManagedSessionTurn }} from {json.dumps(admission_ts.as_uri())};
import {{ goalAgentConversationIdentity }} from {json.dumps(scope_ts.as_uri())};
import {{ recoverableProgress }} from {json.dumps(progress_ts.as_uri())};
import {{ settlementIdentity }} from {json.dumps(effect_ts.as_uri())};

const sessionId = "a".repeat(32);
const workspace = "/workspace/repo";
const identityMeta = goalAgentConversationIdentity({{ goal_id: "g1", managed_agent_id: "review-a" }});
const session = {{
  session_id: sessionId,
  goal_id: "g1",
  goal_instance_id: null,
  managed_agent_id: "review-a",
  managed_workspace_path: workspace,
  channel_id: identityMeta.channel_id,
  session_mode: "managed_runtime",
  agent_id: "agy-cli",
  executor_endpoint_id: "agy-cli",
  adapter_kind: "oar_runtime",
  status: "ready",
  active_turn_id: null,
  continue_goal: true,
  upstream_mode: "default",
}};
const goal = {{
  goal_id: "g1",
  goal_instance_id: null,
  workspace_path: workspace,
  status: "active",
  registered_agents: ["review-a"],
}};
const actor = {{
  schema_version: "loopx_managed_session_actor_v0",
  goal_id: "g1",
  goal_instance_id: null,
  agent_id: "review-a",
  session_id: sessionId,
  workspace_path: workspace,
}};
const op = "advancement.{digest}.progress.87";
const request = {{
  operation: "native_turn",
  host: "oar",
  actor,
  turn_instance_id: "managed-session." + op,
  todo_id: "todo_1",
  validation_command: null,
  work_kind: "native_turn",
}};
const restartPrior = {{
  session_id: sessionId,
  client_turn_id: "managed." + op,
  origin: "native_loopx",
  loopx_execution: true,
  automatic_advancement: true,
  status: "failed",
  loopx_request: request,
  delta_count: 0,
  upstream_turn_id: "up-1",
  created_at: "2026-12-25T06:22:43.000000Z",
  started_at: "2026-12-25T06:22:43.100000Z",
  first_event_at: "2026-12-25T06:22:43.200000Z",
  completed_at: "2026-12-25T08:17:58.000000Z",
  error_code: "server_restarted",
  has_error: true,
  response: null,
}};
const unresolvedInspection = {{
  schema_version: "loopx_turn_journal_inspection_v1",
  ok: true,
  goal_matches: true,
  owner_matches: true,
  turn_key_matches: true,
  journal_consistent: true,
  journal_status: "in_progress",
  completed_phases: [],
  effects: [],
  recorded_effects: {{
    host_invoked: null,
    state_written: false,
    quota_spent: false,
    scheduler_acknowledged: false,
  }},
  recovery_decision: {{
    action: "blocked",
    can_continue: false,
    resume_from: "host_execute",
    reinvoke_host: false,
    reason: "host_outcome_unknown",
  }},
}};
const nowReady = Date.parse("2026-12-25T08:20:00.000Z");
const nowEarly = Date.parse("2026-12-25T08:18:10.000Z");

const restartReady = admitManagedSessionTurn({{
  session, goal, goal_active: true, request, queued_turn_count: 0,
  continuation_retry: {{
    quota_recovery: true,
    restart_recovery: true,
    prior: restartPrior,
    journal: "in_progress_unspent",
    inspection: unresolvedInspection,
    now_ms: nowReady,
  }},
}});
const restartEarly = admitManagedSessionTurn({{
  session, goal, goal_active: true, request, queued_turn_count: 0,
  continuation_retry: {{
    quota_recovery: true,
    restart_recovery: true,
    prior: restartPrior,
    journal: "in_progress_unspent",
    inspection: unresolvedInspection,
    now_ms: nowEarly,
  }},
}});
const restartUnsafeJournal = admitManagedSessionTurn({{
  session, goal, goal_active: true, request, queued_turn_count: 0,
  continuation_retry: {{
    quota_recovery: true,
    restart_recovery: true,
    prior: restartPrior,
    journal: "in_progress_unspent",
    inspection: {{ ...unresolvedInspection, completed_phases: ["host_execute"] }},
    now_ms: nowReady,
  }},
}});

const prehostPrior = {{
  ...restartPrior,
  status: "completed",
  upstream_turn_id: null,
  error_code: null,
  has_error: false,
  response: {{
    native_loopx: {{
      schema_version: "loopx_turn_execution_v0",
      mode: "run_once",
      ok: false,
      effects: {{ host_invoked: false, state_written: false, quota_spent: false, scheduler_acknowledged: false }},
    }},
  }},
}};
const prehostReady = admitManagedSessionTurn({{
  session, goal, goal_active: true, request, queued_turn_count: 0,
  continuation_retry: {{
    quota_recovery: true,
    transient_prehost_recovery: true,
    prior: prehostPrior,
    journal: "absent",
    now_ms: nowReady,
  }},
}});
const prehostRejectsQuota = admitManagedSessionTurn({{
  session, goal, goal_active: true, request, queued_turn_count: 0,
  continuation_retry: {{
    quota_recovery: true,
    transient_prehost_recovery: true,
    prior: {{
      ...prehostPrior,
      response: {{
        native_loopx: {{
          ...prehostPrior.response.native_loopx,
          error_code: "quota_exhausted",
        }},
      }},
    }},
    journal: "absent",
    now_ms: nowReady,
  }},
}});

const identity = settlementIdentity({{
  goal_id: "g1",
  agent_id: "review-a",
  todo_id: "todo_1",
  turn_instance_id: "managed-session." + op,
  replan_obligation_id: null,
}});
const baseFacts = {{
  prior: {{
    session_id: sessionId,
    client_turn_id: "managed." + op,
    origin: "native_loopx",
    status: "completed",
    loopx_execution: true,
    created_at: "2026-12-24T16:18:17.000000Z",
    completed_at: "2026-12-24T16:21:21.000000Z",
    _automatic_continuation: true,
  }},
  failure: {{
    ok: false,
    schema_version: "loopx_turn_execution_v0",
    mode: "run_once",
    error_code: "lock_acquire_timeout",
    resume_turn_key: "{turn_key}",
    journal_observation: {{
      scope: "original_turn",
      status: "observed",
      journal_consistent: true,
      journal_status: "in_progress",
      completed_phases: ["host_execute", "typed_result", "validation"],
      recorded_effects: {{ host_invoked: true, state_written: null, quota_spent: false, scheduler_acknowledged: false }},
      recovery_decision: {{ action: "continue", can_continue: true, resume_from: "durable_writeback", reinvoke_host: false, reason: "resolve_prepared_effect" }},
    }},
  }},
  journal: {{
    schema_version: "loopx_turn_journal_v0",
    goal_id: "g1",
    turn_key: "{turn_key}",
    status: "committed",
    host: {{ kind: "oar", executable: "built-in" }},
    host_attempt_count: 1,
    validation_stage: "task_postcondition",
    result_kind: "validated_progress",
    host_result_kind: "validated_progress",
    task_validation: {{ ok: true, status: "passed", validator_kind: "undeclared_progress_boundary" }},
  }},
  inspection: {{
    schema_version: "loopx_turn_journal_inspection_v1",
    ok: true,
    goal_matches: true,
    owner_matches: true,
    turn_key_matches: true,
    journal_consistent: true,
    journal_status: "committed",
    replay_legal: true,
    completed_phases: [
      "host_execute", "typed_result", "validation", "durable_writeback",
      "typed_blocked_writeback_no_spend", "scheduler_apply", "scheduler_ack",
    ],
    recorded_effects: {{ host_invoked: true, state_written: true, quota_spent: false, scheduler_acknowledged: true }},
    recovery_decision: {{ action: "return_existing", can_continue: false, resume_from: null, reinvoke_host: false, reason: "terminal_result_retained" }},
  }},
  identity,
  selected: {{ todo_id: "todo_1", agent_id: "review-a" }},
  admitted: {{ todo_id: "todo_1", agent_id: "review-a", claimed_by: "review-a" }},
}};

const noSpendCommittedOk = recoverableProgress(session, request, actor, baseFacts);
const unspentWithoutPhaseRejected = recoverableProgress(session, request, actor, {{
  ...baseFacts,
  inspection: {{
    ...baseFacts.inspection,
    completed_phases: ["host_execute", "typed_result", "validation", "durable_writeback", "scheduler_apply", "scheduler_ack"],
  }},
}});

console.log(JSON.stringify({{
  restartReady,
  restartEarly,
  restartUnsafeJournal,
  prehostReady,
  prehostRejectsQuota,
  noSpendCommittedOk,
  unspentWithoutPhaseRejected,
}}));
"""
    out = _run_node(script)
    assert out["restartReady"] == {"retry_allowed": True, "retry_operation": f"advancement.{digest}.progress.87.precommit-retry"}
    assert out["restartEarly"]["retry_allowed"] is False
    assert isinstance(out["restartEarly"].get("next_eligible_at_ms"), int)
    assert out["restartUnsafeJournal"] == {"retry_allowed": False}
    assert out["prehostReady"] == {"retry_allowed": True, "retry_operation": f"advancement.{digest}.progress.87.precommit-retry"}
    assert out["prehostRejectsQuota"] == {"retry_allowed": False}
    assert out["noSpendCommittedOk"] == {}
    assert out["unspentWithoutPhaseRejected"] is None


def test_managed_history_stop_superseder_and_held_choice_expiry(tmp_path: Path) -> None:
    from loopx.chat.store import ChatSessionStore
    from loopx.capabilities.native_chat.managed_history import managed_history

    store = ChatSessionStore(tmp_path)
    created = store.create_session(
        goal_id="g1", agent_id="agy-cli", adapter_kind="oar_runtime",
        upstream_thread_id="t-1", executor_endpoint_id="agy-cli",
    )
    sid = created["session_id"]
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "g1", "goal_instance_id": None, "agent_id": "review-a",
        "session_id": sid, "workspace_path": str(tmp_path),
    }
    t_owner = store.accept_managed_turn(
        sid, client_turn_id="managed.input.owner-1", message="continue",
        display_message="continue", origin="web", loopx_execution=True,
        loopx_request={"operation": "native_turn", "work_kind": "owner_instruction", "actor": actor},
    )
    store.update_turn(sid, t_owner.turn["turn_id"], status="completed", completed_at="2026-12-25T10:05:00Z")
    store.update_session(sid, active_turn_id=None)

    index = managed_history(store, sid, {"todo_1": "advancement." + "a" * 40})
    assert index.latest_stop_superseder is not None
    assert index.latest_stop_superseder.isoformat() == "2026-12-25T10:05:00+00:00"
    assert index.attempt_count == 0


def test_turn_result_blocked_no_spend_replay_and_material_effect() -> None:
    turn_result_url = (REPO_ROOT / "loopx/control_plane/turn_driver/turn_result.ts").resolve().as_uri()
    controller_url = (REPO_ROOT / "loopx/control_plane/turn_driver/loop_controller.ts").resolve().as_uri()
    turn_key = "sha256:" + "d" * 64
    effect_id = "g1:field-researcher:todo_1:managed-session.advancement.aaaa.progress.3"
    script = f"""
import {{ blockedNoSpendWriteback, materialEffect }} from {json.dumps(turn_result_url)};
import {{ qualifyExecution }} from {json.dumps(controller_url)};

const base = {{
  schema_version: "loopx_turn_execution_v0",
  ok: true,
  dry_run: false,
  replayed: true,
  status: "committed",
  result_kind: "validated_progress",
  resume_turn_key: {json.dumps(turn_key)},
  quota_slot_spend_count: 0,
  effects: {{ host_invoked: false, state_written: false, quota_spent: false, scheduler_acknowledged: false }},
  scheduler: {{ completed: true }},
  receipt: {{
    schema_version: "loopx_turn_receipt_validation_v0",
    ok: true,
    status: "committed",
    result_kind: "validated_progress",
    turn_key: {json.dumps(turn_key)},
    settlement_effect_id: {json.dumps(effect_id)},
    closeout_kind: "typed_blocked_writeback_no_spend",
    commit_eligibility: {{ writeback: true, quota_spend: false, scheduler_ack: true }},
    lineage: {{ goal_id: "g1", agent_id: "field-researcher", todo_id: "todo_1" }},
  }},
  settlement_result: {{
    ok: true,
    receipts: [
      {{ step_kind: "validation", status: "committed", effect_id: {json.dumps(effect_id)} }},
      {{ step_kind: "durable_writeback", status: "committed", effect_id: {json.dumps(effect_id)} }},
    ],
  }},
}};

const okBlocked = blockedNoSpendWriteback(base);
const okEffect = materialEffect(base, {json.dumps(effect_id)});
const qualified = qualifyExecution(base);

const expectError = (fn) => {{
  try {{ fn(); return null; }} catch (e) {{ return String(e?.message || e); }}
}};

const missingCloseout = expectError(() => materialEffect({{
  ...base,
  receipt: {{ ...base.receipt, closeout_kind: "normal_writeback" }},
}}, {json.dumps(effect_id)}));

const nonZeroSpendCount = expectError(() => materialEffect({{
  ...base,
  quota_slot_spend_count: 1,
}}, {json.dumps(effect_id)}));

const missingScheduler = expectError(() => materialEffect({{
  ...base,
  scheduler: {{ completed: false }},
}}, {json.dumps(effect_id)}));

console.log(JSON.stringify({{
  okBlocked, okEffect, qualifiedStatus: qualified.status, qualifiedEffect: qualified.settlement_effect_id,
  missingCloseout, nonZeroSpendCount, missingScheduler,
}}));
"""
    out = _run_node(script)
    assert out["okBlocked"] is True
    assert out["okEffect"] == effect_id
    assert out["qualifiedStatus"] == "committed"
    assert out["qualifiedEffect"] == effect_id
    assert "ordered validation/writeback/spend" in out["missingCloseout"]
    assert "ordered validation/writeback/spend" in out["nonZeroSpendCount"]
    assert "scheduler handoff" in out["missingScheduler"]


def test_latest_advancement_attempt_discovers_precommit_retry_after_midturn_restart(tmp_path: Path) -> None:
    from loopx.chat.store import ChatSessionStore
    from loopx.capabilities.native_chat.managed_history import managed_history
    from loopx.capabilities.native_chat.steward_monitor_turns import (
        ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
        latest_advancement_attempt,
    )

    store = ChatSessionStore(tmp_path)
    created = store.create_session(
        goal_id="g1", agent_id="agy-cli", adapter_kind="oar_runtime",
        upstream_thread_id="t-eb", executor_endpoint_id="agy-cli",
    )
    sid = created["session_id"]
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "g1", "goal_instance_id": None, "agent_id": "edgebench",
        "session_id": sid, "workspace_path": str(tmp_path),
    }
    base = "advancement." + "b" * 40
    op87 = f"{base}.progress.87"
    retry87 = op87 + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX

    t_primary = store.accept_managed_turn(
        sid, client_turn_id="managed." + op87, message="advance",
        display_message="advance", origin="native_loopx", loopx_execution=True,
        automatic_continuation=True,
        loopx_request={"operation": "native_turn", "work_kind": "native_turn", "actor": actor, "todo_id": "todo_1", "turn_instance_id": "managed-session." + op87},
    )
    store.update_turn(
        sid, t_primary.turn["turn_id"], status="failed", error_code="server_restarted",
        upstream_turn_id="u-midturn", completed_at="2026-12-25T06:22:43Z",
    )
    store.update_session(sid, active_turn_id=None)

    t_retry = store.accept_managed_turn(
        sid, client_turn_id="managed." + retry87, message="advance",
        display_message="advance", origin="native_loopx", loopx_execution=True,
        automatic_continuation=True,
        loopx_request={"operation": "native_turn", "work_kind": "native_turn", "actor": actor, "todo_id": "todo_1", "turn_instance_id": "managed-session." + retry87},
    )
    store.update_turn(
        sid, t_retry.turn["turn_id"], status="completed", completed_at="2026-12-25T13:52:02Z",
        response={"native_loopx": {"ok": True, "status": "committed", "result_kind": "validated_progress"}},
    )
    store.update_session(sid, active_turn_id=None)

    index = managed_history(store, sid, {"todo_1": base})
    # Cache initially only contains the primary attempt (as after resolve_advancement_attempt_id).
    cache = {op87: store.load_turn(sid, t_primary.turn["turn_id"])}
    found = latest_advancement_attempt(store, actor, op87, cache, index=index)
    assert found is not None
    assert found[0] == retry87
    assert found[1]["turn_id"] == t_retry.turn["turn_id"]
    # Also works when index is omitted (falls back to cached store lookup).
    found_no_index = latest_advancement_attempt(store, actor, op87, {op87: store.load_turn(sid, t_primary.turn["turn_id"])})
    assert found_no_index is not None
    assert found_no_index[0] == retry87


def test_resolve_advancement_attempt_id_delegates_primary_action_selection_required_to_recheck(
    tmp_path: Path,
) -> None:
    from loopx.chat.store import ChatSessionStore
    from loopx.capabilities.native_chat.steward_monitor_turns import (
        ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
        resolve_advancement_attempt_id,
    )

    store = ChatSessionStore(tmp_path)
    created = store.create_session(
        goal_id="g1", agent_id="agy-cli", adapter_kind="oar_runtime",
        upstream_thread_id="t-pbb", executor_endpoint_id="agy-cli",
    )
    sid = created["session_id"]
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "g1", "goal_instance_id": None, "agent_id": "personal-bots-builder",
        "session_id": sid, "workspace_path": str(tmp_path),
    }
    base = "advancement.choice." + "c" * 40
    t_primary = store.accept_managed_turn(
        sid, client_turn_id="managed." + base, message="advance",
        display_message="advance", origin="native_loopx", loopx_execution=True,
        automatic_continuation=True,
        loopx_request={"operation": "native_turn", "work_kind": "native_turn", "actor": actor, "turn_instance_id": "managed-session." + base},
    )
    store.update_turn(
        sid, t_primary.turn["turn_id"], status="completed", completed_at="2026-12-25T13:55:43Z",
        response={"native_loopx": {
            "ok": False, "schema_version": "loopx_turn_execution_v0", "mode": "run_once",
            "error_code": "action_selection_required", "selection_required": True,
            "effects": {"host_invoked": True, "state_written": True, "quota_spent": False, "scheduler_acknowledged": False},
            "agent_selection": {"host_invoked": True, "todo_id": None},
        }},
    )
    store.update_session(sid, active_turn_id=None)

    seen: list[str] = []
    # Past precommit cooldown and recheck approves -> advances to .precommit-retry even with state_written=True.
    now_past = 1798207500.0
    retry_id = resolve_advancement_attempt_id(
        store, actor, base, now=now_past, cache={},
        recheck=lambda token, _turn: (seen.append(token), True)[1],
    )
    assert retry_id == base + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX
    assert seen == [base]

    # When recheck denies -> fails closed (None).
    assert resolve_advancement_attempt_id(
        store, actor, base, now=now_past, cache={}, recheck=lambda _token, _turn: False,
    ) is None

    # Before cooldown elapses -> fails closed without calling recheck.
    early_calls: list[str] = []
    now_early = 1798206945.0
    assert resolve_advancement_attempt_id(
        store, actor, base, now=now_early, cache={},
        recheck=lambda token, _turn: (early_calls.append(token), True)[1],
    ) is None
    assert early_calls == []

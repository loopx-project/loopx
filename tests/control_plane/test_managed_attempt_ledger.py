"""Unit tests for the typed TS ManagedAttemptLedger state machine."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

import pytest

from tests.control_plane.canonical_authority_fixture import continuation_inventory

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
const early = ledger.evaluateManagedRetryDelay(completedMicros, 1_700_000_030_000, 60, "advancement.{digest}.quota-retry.1", "server_restarted");
const ready = ledger.evaluateManagedRetryDelay(completedMicros, 1_700_000_060_000, 60, "advancement.{digest}.quota-retry.1", "server_restarted");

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
    assert out["early"] == {"retry_allowed": False, "next_eligible_at_ms": 1_700_000_060_000, "reason": "server_restarted"}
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
  upstream_turn_id: null,
  created_at: "2026-12-25T06:22:43.000000Z",
  started_at: "2026-12-25T06:22:43.100000Z",
  first_event_at: null,
  completed_at: "2026-12-25T08:17:58.000000Z",
  error_code: "server_restarted",
  interrupt_requested: false,
  has_error: true,
  response: null,
}};
const unstartedInspection = {{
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
    host_invoked: false,
    state_written: false,
    quota_spent: false,
    scheduler_acknowledged: false,
  }},
  recovery_decision: {{
    action: "continue",
    can_continue: true,
    resume_from: "host_execute",
    reinvoke_host: true,
    reason: "resume_in_progress",
  }},
}};
const nowReady = Date.parse("2026-12-25T08:20:00.000Z");
const nowEarly = Date.parse("2026-12-25T08:18:10.000Z");

const restart = (patch = {{}}) => admitManagedSessionTurn({{
  session, goal, goal_active: true, request, queued_turn_count: 0,
  continuation_retry: {{
    quota_recovery: true, prior: restartPrior, journal: "present",
    inspection: unstartedInspection, now_ms: nowReady, ...patch,
  }},
}});
const restartReady = restart();
const restartEarly = restart({{now_ms: nowEarly}});
// A dispatch may finish externally after Chat loses the terminal response.
const unresolved = {{
  ...unstartedInspection,
  recorded_effects: {{...unstartedInspection.recorded_effects, host_invoked: null}},
  recovery_decision: {{...unstartedInspection.recovery_decision, action: "blocked",
    can_continue: false, reinvoke_host: false, reason: "host_outcome_unknown"}},
}};
const launched = {{...restartPrior, upstream_turn_id: "up-1", first_event_at: restartPrior.started_at}};
const unsafeRestarts = [
  // Chat saw an upstream launch after the last recoverable journal snapshot.
  {{prior: launched}},
  {{prior: launched, journal: "absent", inspection: null}},
  {{inspection: unresolved}},
  {{inspection: {{...unstartedInspection, recovery_decision: unresolved.recovery_decision}}}},
  {{inspection: {{...unstartedInspection, recorded_effects: unresolved.recorded_effects}}}},
  {{inspection: {{...unstartedInspection, completed_phases: ["host_execute"]}}}},
  {{inspection: {{...unstartedInspection, owner_matches: false}}}},
  {{inspection: {{...unstartedInspection, turn_key_matches: false}}}},
  {{inspection: {{...unstartedInspection, goal_matches: false}}}},
  {{inspection: null}},
  {{journal: "absent"}},
  {{prior: {{...restartPrior, interrupt_requested: true}}}},
].map(restart);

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
    prior: prehostPrior,
    journal: "absent",
    now_ms: nowReady,
  }},
}});
const prehostRejectsQuota = admitManagedSessionTurn({{
  session, goal, goal_active: true, request, queued_turn_count: 0,
  continuation_retry: {{
    quota_recovery: true,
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
  unsafeRestarts,
  prehostReady,
  prehostRejectsQuota,
  noSpendCommittedOk,
  unspentWithoutPhaseRejected,
}}));
"""
    out = _run_node(script)
    assert out["restartReady"] == {"retry_allowed": True, "retry_operation": f"advancement.{digest}.progress.87.precommit-retry"}
    assert out["restartEarly"]["retry_allowed"] is False
    assert out["restartEarly"]["reason"] == "server_restarted"
    assert isinstance(out["restartEarly"].get("next_eligible_at_ms"), int)
    assert out["unsafeRestarts"] == [{"retry_allowed": False}] * 12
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


def test_phase5_ts_held_frontier_bypass_admission_and_replan_semantics() -> None:
    """TS admission and replan_semantics admit held_frontier_bypass fail-closed."""
    repo_root = Path(__file__).resolve().parents[2]
    admission_ts = repo_root / "loopx/control_plane/collaboration/managed_session_admission.ts"
    replan_ts = repo_root / "loopx/control_plane/work_items/replan_semantics.ts"
    digest = "a" * 64
    session_id = "1" * 32
    replan_id = "managed-session.replan." + "b" * 40

    script = f"""
import {{ admitManagedSessionIdentity, admitManagedSessionTurn }} from {json.dumps(admission_ts.as_uri())};
import {{
  HELD_FRONTIER_BYPASS_KIND,
  parseReceiptReviewCheckpoints,
  readHeldFrontierBypassRevision,
  requiredSemanticOutcomes,
}} from {json.dumps(replan_ts.as_uri())};

const goal = {{
  goal_id: "g1", goal_instance_id: null,
  registered_agents: ["worker-a"], workspace_path: "/tmp/repo",
}};
const identity = admitManagedSessionIdentity({{
  goal, goal_active: true, workspace_path: goal.workspace_path, managed_agent_id: "worker-a",
}});
const actor = {{
  schema_version: "loopx_managed_session_actor_v0",
  goal_id: "g1", goal_instance_id: null, agent_id: "worker-a",
  session_id: "{session_id}", workspace_path: "/tmp/wt",
}};
const session = {{
  ...identity,
  session_id: "{session_id}", goal_id: "g1", managed_agent_id: "worker-a",
  session_mode: "managed_runtime", agent_id: "agy-cli", executor_endpoint_id: "agy-cli",
  adapter_kind: "oar_runtime", managed_workspace_path: "/tmp/repo",
  managed_worktree: "/tmp/wt", managed_worktree_registration: "d".repeat(64),
  status: "ready", active_turn_id: null, continue_goal: true,
  upstream_mode: "default", upstream_thread_id: "t-1", updated_at: "rev-1",
}};
const baseReq = {{
  operation: "native_turn", host: "oar", actor,
  turn_instance_id: "{replan_id}", todo_id: null, work_kind: "native_turn",
  validation_command: null,
  held_frontier_bypass: {{ held_advancement_digest: "{digest}" }},
}};

const admitted = admitManagedSessionTurn({{
  session, goal, goal_active: true, request: baseReq, queued_turn_count: 0, observed_worktree: "/tmp/wt",
}});

function rejects(req) {{
  try {{
    admitManagedSessionTurn({{ session, goal, goal_active: true, request: req, queued_turn_count: 0, observed_worktree: "/tmp/wt" }});
    return false;
  }} catch (err) {{
    return String(err);
  }}
}}

const badDigest = rejects({{ ...baseReq, held_frontier_bypass: {{ held_advancement_digest: "not-hex" }} }});
const withTodo = rejects({{ ...baseReq, todo_id: "todo_1" }});
const badTurnId = rejects({{ ...baseReq, turn_instance_id: "managed-session.advancement." + "b".repeat(40) }});
const mixedSources = rejects({{
  ...baseReq,
  idle_delegation: {{ frontier_revision: "c".repeat(64), held_advancement_digest: "{digest}" }},
}});

const trigger = {{
  kind: HELD_FRONTIER_BYPASS_KIND,
  frontier_revision: "{digest}",
  agent_id: "worker-a",
  reason: "All open Agent Todos are held by scoped user_action_required stops with no global user_gate.",
}};
const checkpoints = parseReceiptReviewCheckpoints(HELD_FRONTIER_BYPASS_KIND, "{digest}");
const parsedRev = readHeldFrontierBypassRevision(HELD_FRONTIER_BYPASS_KIND, "{digest}");
const outcomes = requiredSemanticOutcomes({{ required: true, triggers: [trigger] }});

console.log(JSON.stringify({{
  kind: HELD_FRONTIER_BYPASS_KIND,
  admittedOk: Boolean(admitted && admitted.actor && admitted.actor.agent_id === "worker-a"),
  badDigest: Boolean(badDigest),
  withTodo: Boolean(withTodo),
  badTurnId: Boolean(badTurnId),
  mixedSources: Boolean(mixedSources),
  checkpoints,
  parsedRev,
  outcomes,
}}));
"""
    data = _run_node(script)
    assert data["kind"] == "held_frontier_bypass"
    assert data["admittedOk"] is True
    assert data["badDigest"] is True
    assert data["withTodo"] is True
    assert data["badTurnId"] is True
    assert data["mixedSources"] is True
    assert data["checkpoints"] == [{"kind": "held_frontier_bypass", "frontier_revision": digest}]
    assert data["parsedRev"] == digest
    assert "fresh_vision_path_outcome" in data["outcomes"]


def test_phase5_goal_frontier_held_bypass_obligation_and_anti_spin_ack() -> None:
    """Core emits one held_frontier_bypass obligation per digest, blocked by global user_gate or ack."""
    from loopx.control_plane.goals.goal_frontier import build_goal_frontier_projection_context_from_status
    from loopx.control_plane.todos.todo_semantics import advancement_snapshot_digest

    open_todo = {
        "todo_id": "todo_coarse",
        "role": "agent",
        "claimed_by": "worker-a",
        "task_class": "advancement_task",
        "status": "open",
        "priority": "P1",
        "text": "Review PRs and deploy",
        "content_revision": "rev-coarse-1",
        "updated_at": "2026-12-25T10:00:00Z",
    }
    items = [open_todo]
    digest = advancement_snapshot_digest(items, "worker-a")
    assert digest and len(digest) == 64

    bypass_req = {"agent_id": "worker-a", "frontier_revision": digest}
    agent_summary = {"open_count": 1, "advancement_open_count": 1}

    def _eval(
        *,
        user_summary: dict[str, Any],
        latest_ack: dict[str, Any] | None = None,
        bypass: dict[str, Any] | None = bypass_req,
    ) -> dict[str, Any] | None:
        item: dict[str, Any] = {"goal_id": "g1", "status": "active"}
        if latest_ack is not None:
            item["autonomous_replan_ack"] = latest_ack
        status_payload: dict[str, Any] = {"run_history": {"goals": []}}
        if bypass is not None:
            status_payload["held_frontier_bypass_request"] = bypass
        ctx = build_goal_frontier_projection_context_from_status(
            goal_id="g1",
            agent_id="worker-a",
            status_payload=status_payload,
            item=item,
            project_asset=None,
            user_todo_summary=user_summary,
            agent_todo_summary=agent_summary,
            work_lane_contract=None,
            neutral_replan_ack_classifications=set(),
            agent_todo_source_items=items,
            goal_status="active",
        )
        return ctx.get("frontier_replan_obligation") or ctx.get("replan_obligation")

    # 1) Active goal, 0 global user_gates (even with 6 ordinary user_action items), matching digest -> emits bypass!
    ob = _eval(user_summary={"open_count": 6, "gate_open_items": []})
    assert ob is not None and ob["required"] is True
    assert any(t["kind"] == "held_frontier_bypass" and t["frontier_revision"] == digest for t in ob["triggers"])

    # 2) Anti-spin: once effective_replan_ack discharges this digest, Core suppresses re-emission (0-Token quiet).
    ob_acked = _eval(
        user_summary={"open_count": 6, "gate_open_items": []},
        latest_ack={
            "schema_version": "replan_ack_v0",
            "recorded": True,
            "agent_id": "worker-a",
            "replan_obligation_id": ob["obligation_id"],
            "replan_trigger_checkpoints": [{"kind": "held_frontier_bypass", "frontier_revision": digest}],
            "semantic_delta": {
                "accepted": True,
                "obligation_id": ob["obligation_id"],
                "outcomes": ["fresh_vision_path_outcome"],
            },
            "recorded_at": "2026-12-25T10:05:00Z",
        },
    )
    assert ob_acked is None or not any(t["kind"] == "held_frontier_bypass" for t in ob_acked.get("triggers") or ())

    # 3) Global user_gate open -> MUST NOT emit held_frontier_bypass.
    ob_gated = _eval(user_summary={"open_count": 1, "gate_open_items": [{"todo_id": "todo_global_gate", "status": "open"}]})
    assert ob_gated is None or not any(t["kind"] == "held_frontier_bypass" for t in ob_gated.get("triggers") or ())

    # 4) Stale digest mismatch -> MUST NOT emit held_frontier_bypass.
    ob_stale = _eval(
        user_summary={"open_count": 6, "gate_open_items": []},
        bypass={"agent_id": "worker-a", "frontier_revision": "0" * 64},
    )
    assert ob_stale is None or not any(t["kind"] == "held_frontier_bypass" for t in ob_stale.get("triggers") or ())

    # 5) Zero open User Todos (direct agent question, no non-blocking user_action split-brain) -> stays quiet.
    ob_no_user = _eval(user_summary={"open_count": 0, "gate_open_items": []})
    assert ob_no_user is None or not any(t["kind"] == "held_frontier_bypass" for t in ob_no_user.get("triggers") or ())

    # A ready deferred alternative can prompt planning, never direct execution.
    agent_summary["current_agent_deferred_resume_count"] = 1
    ready = _eval(user_summary={"open_count": 0, "gate_open_items": []})
    assert ready and any(t["kind"] == "held_frontier_bypass" for t in ready["triggers"])
    assert _eval(user_summary={"open_count": 0, "gate_open_items": []}, bypass=None) == ob_no_user


def test_phase5_user_action_stop_triggers_bypass_replan_and_owner_wake_supersedes_stops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Split-brain user_action_required triggers bypass replan; ordinary wait stays quiet; owner_wake wakes both."""
    from types import SimpleNamespace
    from unittest.mock import Mock
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation
    from loopx.capabilities.native_chat import managed_retry as mr
    from loopx.control_plane.todos.todo_semantics import advancement_snapshot_digest

    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "g1", "goal_instance_id": None, "agent_id": "worker-a", "session_id": "s1",
    }
    todo = {
        "todo_id": "todo_coarse", "role": "agent", "claimed_by": "worker-a", "task_class": "advancement_task",
        "status": "open", "priority": "P1", "content_revision": "rev-coarse-1", "updated_at": "2026-12-25T10:00:00Z",
    }
    digest = advancement_snapshot_digest([todo], "worker-a")
    assert digest

    # The same launch fence checks both review sources.
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_a, **_kw: [todo])
    continuation.verify_idle_review(SimpleNamespace(), actor, {"held_advancement_digest": digest}, tmp_path, tmp_path)
    with pytest.raises(ValueError, match="held frontier changed"):
        continuation.verify_idle_review(SimpleNamespace(), actor, {"held_advancement_digest": "0" * 64}, tmp_path, tmp_path)

    # Advance_idle_session: user_action_required hold -> offers a held review
    # whereas ordinary wait hold -> returns None (zero spin).
    def _run_idle(stop_kind: str) -> tuple[Any, list[str]]:
        bypass_calls: list[str] = []
        service = Mock()
        service._wake_id = None
        service.controller.registry_path = tmp_path / "registry.json"
        service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
        service.submit.return_value = ({"turn_id": "t_bypass"}, True)

        monkeypatch.setattr(continuation, "native_command", lambda *_a, **_kw: {
            "should_run": True, "effective_action": "normal_run", "selected_todo": todo,
        })
        monkeypatch.setattr(continuation, "native_agent_inventory", continuation_inventory([todo]))
        monkeypatch.setattr(continuation, "recent_automatic_turns", lambda *_a, **_kw: [])
        monkeypatch.setattr(continuation, "held_choice_ids", lambda *_a, **_kw: set())
        monkeypatch.setattr(
            "loopx.capabilities.native_chat.managed_history.managed_history",
            lambda *_a, **_kw: SimpleNamespace(latest_stop_superseder=None),
        )
        monkeypatch.setattr(
            "loopx.capabilities.native_chat.managed_route.persisted_revisions",
            lambda _s, _c, _a, revs, **_kw: revs,
        )
        monkeypatch.setattr(
            "loopx.capabilities.native_chat.managed_progress.settle_displaced_progress",
            lambda *_a, **_kw: False,
        )

        def fake_resolve(_store, _actor, *, on_wait=None, **_kw):
            if on_wait:
                on_wait(False, {"review_if_idle": True} if stop_kind == "user_action_required" else None)
            return None

        monkeypatch.setattr(continuation, "_next_advancement", fake_resolve)

        def submit(_svc, _act, *, review=None, intake=None, observed=None, cancelled=None):
            if not review:
                return None
            assert callable(cancelled) and not cancelled()
            assert intake is None and "frontier_revision" not in review
            bypass_calls.append(review["held_advancement_digest"])
            return {"turn_id": "t_bypass"}

        monkeypatch.setattr(continuation, "_submit_idle_replan", submit)
        return continuation.advance_idle_session(service, actor), bypass_calls

    res_ua, calls_ua = _run_idle("user_action_required")
    assert res_ua == {"turn_id": "t_bypass"}
    assert calls_ua == [digest]

    res_wait, calls_wait = _run_idle("wait")
    assert res_wait is None
    assert calls_wait == []

    # held_choice_ids: owner_wake supersedes stopped wait & user_action_required,
    # populates user_action_held when not owner_wake, and NEVER supersedes failed/quota_exhausted.
    rev = "advancement." + "d" * 40
    choices = {"todo_coarse": rev}
    base_op = mr.choice_operation(choices)

    def _make_choice_turn(status: str, result_kind: str, error_code: str | None = None) -> dict[str, Any]:
        native: dict[str, Any] = {
            "ok": status == "stopped",
            "status": status,
            "result_kind": result_kind,
            "agent_selection": {"todo_id": "todo_coarse", "host_invoked": True},
        }
        if error_code:
            native["error_code"] = error_code
        return {
            "turn_id": "t-choice",
            "session_id": "s1",
            "client_turn_id": "managed." + base_op,
            "origin": "native_loopx",
            "status": "completed",
            "completed_at": "2026-12-25T10:00:00Z",
            "loopx_execution": True,
            "_automatic_continuation": True,
            "loopx_request": {
                "operation": "native_turn", "work_kind": "native_turn", "host": "oar",
                "actor": actor, "todo_id": None, "advancement_choices": choices,
                "turn_instance_id": "managed-session." + base_op,
            },
            "response": {"native_loopx": native},
        }

    def _check_held(turn: dict[str, Any], *, owner_wake: bool) -> tuple[set[str], set[str]]:
        fake_index = SimpleNamespace(
            earlier_choices=lambda *_a: [turn],
            latest_stop_superseder=None,
        )
        monkeypatch.setattr(mr, "retained_choice_owner", lambda *_a: actor)
        monkeypatch.setattr(mr, "_owned_execution", lambda *_a, **_kw: True)
        monkeypatch.setattr(mr, "_choice_needs_progress", lambda *_a: False)
        monkeypatch.setattr(mr, "_progress_after_wait", lambda *_a, **_kw: None)
        monkeypatch.setattr(mr, "task_stop_observation", lambda *_a, **_kw: None)
        monkeypatch.setattr(
            mr,
            "scheduled_turn_followups",
            lambda _g, stopped, **_kw: [{"exclude_todo_id": "todo_coarse"}] if stopped else [],
        )
        ua_held: set[str] = set()
        excluded = mr.held_choice_ids(
            Mock(), {"session_id": "s1"}, actor, {}, {"todo_coarse": rev},
            index=fake_index, owner_wake=owner_wake, user_action_held=ua_held,
        )
        return excluded, ua_held

    ua_turn = _make_choice_turn("stopped", "user_action_required")
    excl_idle, ua_idle = _check_held(ua_turn, owner_wake=False)
    assert excl_idle == {"todo_coarse"} and ua_idle == {"todo_coarse"}
    excl_wake, ua_wake = _check_held(ua_turn, owner_wake=True)
    assert excl_wake == set() and ua_wake == set()

    wait_turn = _make_choice_turn("stopped", "wait")
    excl_w_idle, ua_w_idle = _check_held(wait_turn, owner_wake=False)
    assert excl_w_idle == {"todo_coarse"} and ua_w_idle == set()
    excl_w_wake, _ = _check_held(wait_turn, owner_wake=True)
    assert excl_w_wake == set()

    wait_turn["response"]["native_loopx"]["turn_start_capability_hook_dispatch"] = {"uncertain_local_effects": True}
    assert _check_held(wait_turn, owner_wake=True)[0] == {"todo_coarse"}

    quota_turn = _make_choice_turn("failed", "host_failure", error_code="quota_exhausted")
    excl_q_wake, _ = _check_held(quota_turn, owner_wake=True)
    assert excl_q_wake == {"todo_coarse"}


def test_phase5_next_advancement_owner_wake_supersedes_user_action_required_with_null_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When task_stop_observation returns None (e.g. user_action_required with state_written=False), owner_wake still supersedes the stop."""
    from types import SimpleNamespace
    from unittest.mock import Mock
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation
    from loopx.capabilities.native_chat.managed_history import ManagedHistory

    base = "advancement." + "e" * 40
    actor = {"session_id": "s1", "agent_id": "worker-a", "goal_id": "g1"}
    execution = {
        "ok": True,
        "status": "stopped",
        "result_kind": "user_action_required",
        "task_read_only": False,
        "receipt": {"lineage": {"todo_id": "todo_coarse", "agent_id": "worker-a", "goal_id": "g1"}},
    }
    turns = {
        f"managed.{base}": {
            "turn_id": "t0",
            "client_turn_id": f"managed.{base}",
            "status": "completed",
            "completed_at": "2026-12-25T10:00:00Z",
            "_automatic_continuation": True,
            "loopx_request": {"todo_id": "todo_coarse", "turn_instance_id": f"managed-session.{base}"},
            "response": {"native_loopx": execution},
        }
    }
    store = Mock()
    store.load_session.return_value = {"session_id": "s1", "agent_id": "codex"}
    store.turn_for_client.side_effect = lambda _s, cid, **_kw: turns.get(cid)

    monkeypatch.setattr(continuation, "resolve_advancement_attempt_id", lambda _s, _a, op, **_kw: None if f"managed.{op}" in turns else op)
    monkeypatch.setattr(continuation, "latest_advancement_attempt", lambda _s, _a, op, _c, **_kw: (op, turns[f"managed.{op}"]))
    monkeypatch.setattr(continuation, "retry_candidate", lambda _s, _a, _op, latest, _p: (None, latest))
    # Simulate real task_stop_observation returning None for user_action_required with state_written=False!
    monkeypatch.setattr(continuation, "task_stop_observation", lambda *_a, **_kw: None)
    monkeypatch.setattr(continuation, "_owned_execution", lambda *_a, **_kw: True)
    monkeypatch.setattr(
        continuation,
        "resolve_validated_progress_continuation_step",
        lambda **kw: kw["on_stop"](SimpleNamespace(status="stopped", result_kind="user_action_required"),
                                   {"review_if_idle": True}),
    )
    index = ManagedHistory(attempt_count=1)
    wake = {"should_run": True, "selected_todo": {"todo_id": "todo_coarse"}}

    # Idle tick (owner_wake=False): stays retained (None) and marks user_action_stop.
    ua_stops: list[bool] = []
    assert continuation._next_advancement(
        store, actor, base=base, todo_ids={"todo_coarse"},
        controller=SimpleNamespace(), decision_for=lambda *_a: wake,
        on_wait=lambda _, window: ua_stops.append(window["review_if_idle"]),
        wake_decision=wake, index=index, owner_wake=False,
    ) is None
    assert ua_stops == [True]

    # Explicit owner Retry (owner_wake=True): supersedes user_action_required even with proof=None -> advances to .progress.1!
    resumed = continuation._next_advancement(
        store, actor, base=base, todo_ids={"todo_coarse"},
        controller=SimpleNamespace(), decision_for=lambda *_a: wake,
        wake_decision=wake, index=index, owner_wake=True,
    )
    assert resumed == f"{base}.progress.1"


def test_phase5b_closed_task_window_accepts_user_action_required_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """TS progressHistory + managed_retry.task_stop_observation accept historical user_action_required windows."""
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_retry
    from loopx.control_plane.turn_driver.loop_controller import resolve_validated_progress_continuation_step

    goal_id, agent_id, todo_id = "g1", "a1", "t1"
    turn_key_1 = "sha256:" + "1" * 64
    turn_key_2 = "sha256:" + "2" * 64
    exec_1 = {
        "schema_version": "loopx_turn_execution_v0",
        "ok": True,
        "mode": "run_once",
        "dry_run": False,
        "replayed": False,
        "status": "stopped",
        "execution_mode": "isolated-headless",
        "host": {"kind": "codex", "executable": "built-in"},
        "result_kind": "user_action_required",
        "quota_slot_spend_count": 0,
        "effects": {"host_invoked": True, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False},
        "receipt": {
            "ok": True,
            "schema_version": "loopx_turn_receipt_validation_v0",
            "turn_key": turn_key_1,
            "lineage": {"goal_id": goal_id, "agent_id": agent_id, "todo_id": todo_id},
            "settlement_effect_id": f"{goal_id}:{agent_id}:{todo_id}:op1",
            "result_kind": "user_action_required",
            "completed_phases": ["host_execute", "typed_result", "validation"],
            "failed_phase": None,
            "status": "stopped",
            "next_phase": None,
            "commit_eligibility": {"writeback": False, "quota_spend": False, "scheduler_ack": False},
            "errors": [],
        },
        "validation": {"ok": True, "schema_version": "loopx_turn_task_validation_v0", "status": "not_required", "validator_kind": "stop_result", "errors": []},
        "scheduler": {"disposition": "not_applicable"},
    }
    exec_2 = {
        **exec_1,
        "result_kind": "wait",
        "receipt": {
            **exec_1["receipt"],
            "turn_key": turn_key_2,
            "settlement_effect_id": f"{goal_id}:{agent_id}:{todo_id}:op2",
            "result_kind": "wait",
        },
    }
    proof_1 = {
        "turn_key": turn_key_1,
        "receipt": exec_1["receipt"],
        "identity": {
            "goal_id": goal_id,
            "agent_id": agent_id,
            "todo_id": todo_id,
            "turn_instance_id": "op1",
            "effect_id": exec_1["receipt"]["settlement_effect_id"],
        },
        "request_instance": "op1",
        "inspection": {
            "schema_version": "loopx_turn_journal_inspection_v1",
            "journal_consistent": True,
            "replay_legal": True,
            "journal_status": "stopped",
            "turn_key_matches": True,
            "goal_matches": True,
            "owner_matches": True,
            "recorded_effects": {
                "host_invoked": True,
                "state_written": False,
                "quota_spent": False,
                "scheduler_acknowledged": False,
            },
        },
        "source": "codex",
        "journal_host": "codex",
        "automatic": True,
        "bound_todo": todo_id,
    }
    proof_2 = {
        **proof_1,
        "turn_key": turn_key_2,
        "receipt": exec_2["receipt"],
        "identity": {
            "goal_id": goal_id,
            "agent_id": agent_id,
            "todo_id": todo_id,
            "turn_instance_id": "op2",
            "effect_id": exec_2["receipt"]["settlement_effect_id"],
        },
        "request_instance": "op2",
    }

    stopped_receipts: list[object] = []
    step = resolve_validated_progress_continuation_step(
        prior_executions=[exec_1, exec_2],
        lineage={"goal_id": goal_id, "agent_id": agent_id, "todo_id": todo_id},
        on_stop=lambda r, retry: stopped_receipts.append(r),
        stop_observation=proof_2,
        closed_windows={turn_key_1: proof_1},
    )
    assert step is None
    assert len(stopped_receipts) == 1
    assert getattr(stopped_receipts[0], "turn_key", None) == turn_key_2

    # Also verify task_stop_observation enters _journal_observation for user_action_required!
    called = []
    monkeypatch.setattr(managed_retry, "_journal_observation", lambda *_a, **_kw: called.append(True) or None)
    managed_retry.task_stop_observation(
        SimpleNamespace(store=None),
        {"session_id": "s1"},
        {"goal_id": goal_id, "agent_id": agent_id},
        {"loopx_request": {"host": "codex", "todo_id": todo_id}},
        exec_1,
        latest=True,
    )
    assert called == [True]


def test_agy_oar_bloat_thread_rotation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep rotation tied to transcript and terminal failure evidence."""
    from unittest.mock import Mock
    from loopx.chat.oar_chat_adapter import should_rotate_bloated_agy_oar_thread as _should_rotate_bloated_agy_oar_thread

    brain_root = tmp_path / "brain"
    tid = "thread-agy-001"
    log_path = brain_root / tid / ".system_generated" / "logs" / "transcript.jsonl"
    log_path.parent.mkdir(parents=True)
    monkeypatch.setenv("LOOPX_AGY_BRAIN_ROOT", str(brain_root))
    monkeypatch.setenv("LOOPX_AGY_MAX_TRANSCRIPT_BYTES", "1000")

    monkeypatch.setattr("loopx.capabilities.native_chat.managed_progress.native_goal_source", lambda *_: (tmp_path, tmp_path))
    session = {"session_id": "s1", "managed_agent_id": "review-a", "agent_id": "agy-cli", "goal_id": "g"}
    healthy = Mock()
    healthy.store.messages.return_value = []

    # Small healthy thread -> do NOT rotate.
    log_path.write_text('{"type":"PLANNER_RESPONSE"}\n', encoding="utf-8")
    assert _should_rotate_bloated_agy_oar_thread(healthy, session=session, selected_agent="agy-cli", native_resume=tid) is False

    # Oversized thread (>= max_bytes) -> rotate immediately!
    log_path.write_text("x" * 1200, encoding="utf-8")
    assert _should_rotate_bloated_agy_oar_thread(healthy, session=session, selected_agent="agy-cli", native_resume=tid) is True
    # Non-agy-cli or unmanaged session -> never rotate.
    assert _should_rotate_bloated_agy_oar_thread(healthy, session=session, selected_agent="codex", native_resume=tid) is False
    assert _should_rotate_bloated_agy_oar_thread(healthy, session={"session_id": "s1"}, selected_agent="agy-cli", native_resume=tid) is False

    # Short thread (< max_bytes // 3) with a SINGLE transient stream idle timeout MUST NOT rotate.
    log_path.write_text('{"error":"API error (attempt 1): request failed: stream idle timeout (5m0s): context deadline exceeded"}\n', encoding="utf-8")
    assert _should_rotate_bloated_agy_oar_thread(healthy, session=session, selected_agent="agy-cli", native_resume=tid) is False
    untyped_turn = {
        "origin": "native_loopx", "session_id": "s1",
        "status": "completed",
        "response": {"message": "本轮等待后续执行条件。", "native_loopx": {"result_kind": "wait", "host_result": {"classification": "no_typed_host_result"}}},
    }
    healthy_turn = {
        "origin": "native_loopx", "session_id": "s1",
        "status": "completed",
        "response": {"message": "Done", "native_loopx": {"ok": True, "result_kind": "validated_progress"}},
    }
    single_failed = Mock()
    single_failed.store.messages.return_value = [{"turn_id": "turn1"}, {"turn_id": "turn2"}]
    single_failed.store.load_turn.side_effect = lambda _sid, turn_id: untyped_turn if turn_id == "turn2" else healthy_turn
    assert _should_rotate_bloated_agy_oar_thread(single_failed, session=session, selected_agent="agy-cli", native_resume=tid) is False

    # Short thread with >= 2 CONSECUTIVE timeout/untyped failures + stream idle timeout tail -> rotate!
    repeated_failed = Mock()
    repeated_failed.store.messages.return_value = [{"turn_id": "turn1"}, {"turn_id": "turn2"}]
    repeated_failed.store.load_turn.return_value = untyped_turn
    assert _should_rotate_bloated_agy_oar_thread(repeated_failed, session=session, selected_agent="agy-cli", native_resume=tid) is True

    log_path.write_text('{"message":"stream idle timeout"}\n', encoding="utf-8")
    assert not _should_rotate_bloated_agy_oar_thread(repeated_failed, session=session, selected_agent="agy-cli", native_resume=tid)
    log_path.write_text('{"error":"stream idle timeout"}\n', encoding="utf-8")

    # A missing intermediate result cannot prove consecutive failures.
    repeated_failed.store.messages.return_value.insert(1, {"turn_id": "missing"})
    repeated_failed.store.load_turn.side_effect = [untyped_turn, FileNotFoundError(), untyped_turn]
    assert not _should_rotate_bloated_agy_oar_thread(repeated_failed, session=session, selected_agent="agy-cli", native_resume=tid)

    # Medium thread (>= max_bytes // 3) with 1 timeout/untyped failure -> rotate!
    log_path.write_text("y" * 400, encoding="utf-8")
    assert _should_rotate_bloated_agy_oar_thread(single_failed, session=session, selected_agent="agy-cli", native_resume=tid) is True

    # A normal wait can have the very same saved copy as an untyped response and must NOT rotate.
    normal_wait_turn = {
        "origin": "native_loopx", "session_id": "s1",
        "status": "completed",
        "response": {"message": "本轮等待后续执行条件。", "native_loopx": {"result_kind": "wait", "receipt": {"result_kind": "wait"}}},
    }
    wait_ctrl = Mock()
    wait_ctrl.store.messages.return_value = [{"turn_id": "turn1"}]
    wait_ctrl.store.load_turn.return_value = normal_wait_turn
    assert not _should_rotate_bloated_agy_oar_thread(wait_ctrl, session=session, selected_agent="agy-cli", native_resume=tid)
    normal_wait_turn["error_code"] = "executor_timeout"
    assert _should_rotate_bloated_agy_oar_thread(wait_ctrl, session=session, selected_agent="agy-cli", native_resume=tid)

    # Explicit disable via LOOPX_AGY_MAX_TRANSCRIPT_BYTES=0 -> never rotate.
    monkeypatch.setenv("LOOPX_AGY_MAX_TRANSCRIPT_BYTES", "0")
    assert _should_rotate_bloated_agy_oar_thread(repeated_failed, session=session, selected_agent="agy-cli", native_resume=tid) is False


def test_phase5_held_review_scope_is_bound_and_restored(tmp_path: Path) -> None:
    from loopx.control_plane.quota.live_decision_turn_reads import held_review_scope, review_requests

    actor = {"goal_id": "g", "agent_id": "a"}
    proof = {"held_advancement_digest": "d" * 64}
    request = {"agent_id": "a", "request_id": "r", "request_revision": 2, "unsupplied": True}
    content = {"ok": True, "unfinished_delegations": {"planning_request": request}}
    dispatch = {"required_reads": [{"command": "inbox", "hook_id": "manager.context_inbox"}],
                "contexts": [{"command": "inbox", "content": content}]}

    def read(goal="g", agent="a", root=tmp_path, unbound=True):
        return review_requests(None, agent, root=root, goal_id=goal, unbound=unbound)

    with held_review_scope(tmp_path, actor, proof):
        proof["frontier_revision"] = "r:1"
        assert read() == {"held_frontier_bypass_request": {"agent_id": "a", "frontier_revision": "d" * 64}}
        assert not any([read(goal="other"), read(agent="other"), read(root=tmp_path / "other"), read(unbound=False)])
        with held_review_scope(tmp_path, actor, proof):
            assert not read()
            projected = review_requests(dispatch, "a", root=tmp_path, goal_id="g", unbound=True)
            assert projected == {"delegation_planning_request": {"agent_id": "a", "request_id": "r", "request_revision": 2}}
        assert read()
    assert not read()

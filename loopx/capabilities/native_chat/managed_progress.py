"""Finish an interrupted managed settlement through its original Turn without invoking the host."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...control_plane.effect_program import ReceiptBoundReplayPhase, SettlementFailureKind, SettlementIdentity
from ...control_plane.quota.error_codes import QuotaRunIndexConflict
from ...control_plane.quota.settlement import QuotaSettlementReadback
from ...control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
from ...control_plane.turn_driver.journal_store import find_loopx_turn_key_by_instance, load_turn_journal, turn_journal_path
from ...control_plane.turn_driver.recovery import inspect_loopx_turn_journal
from ...file_lock import try_execution_file_lock
from .project_context import native_goal_source
from .steward_turn_common import append_native_result, committed_steward_result_matches_request

if TYPE_CHECKING:
    from ...chat.runtime import ChatRuntimeController
    from ...chat.store import ChatSessionStore


_TASK_RESULTS = ("validated_progress", "validated_completion")


def _resume_phase(observation: object) -> object:
    recovery = observation.get("recovery_decision") if isinstance(observation, Mapping) else None
    return recovery.get("resume_from") if isinstance(recovery, Mapping) else None


def _failure(turn: Mapping[str, Any], *, read_committed: bool = False) -> dict[str, Any] | None:
    from .managed_retry import completed_native_execution

    request = turn.get("loopx_request")
    if not isinstance(request, dict) or request.get("work_kind") != "native_turn":
        return None
    result = completed_native_execution(turn)
    if not isinstance(result, dict) or result.get("ok") is not False or not isinstance(result.get("resume_turn_key"), str):
        return None
    if result.get("error_code") == "refresh_task_lease_unavailable":
        return result
    phase = _resume_phase(result.get("journal_observation"))
    if phase == "validation" and "status" not in result and turn.get("_automatic_continuation") is True:
        return result
    if phase == "durable_writeback" and (
        read_committed or result.get("status") is None or result.get("error_code") == StaleCanonicalQuotaSourceError.code
    ):
        return result
    return result if phase in ("quota_spend", "scheduler_apply") else None


def _settled(evidence: QuotaSettlementReadback, identity: SettlementIdentity) -> bool:
    return evidence.replay_phase == ReceiptBoundReplayPhase.SETTLED and _accounted(evidence, identity)


def _accounted(evidence: QuotaSettlementReadback, identity: SettlementIdentity) -> bool:
    # A paid repair may still owe a Vision checkpoint. Keep that obligation
    # separate from confirming the two original effects.
    return (evidence.identity.value == identity
            and evidence.delivery.failure is None and evidence.spend.failure is None and evidence.writeback.failure is None
            and all(isinstance(row, Mapping) and row.get("settlement_identity") == identity.as_dict()
                    for row in (evidence.writeback_run, evidence.spend_run)))


def _original_task(turn: Mapping[str, Any], failure: Mapping[str, Any]) -> dict[str, Any]:
    from ...control_plane.turn_driver.loop_controller import selection_facts

    return {"request": _fields(turn["loopx_request"], "todo_id", "advancement_choices"),
            "automatic": turn.get("_automatic_continuation"), **selection_facts(failure)}


@dataclass(frozen=True)
class ProgressReadback:
    execution: Mapping[str, object]
    summary: str | None = None
    event_bound: bool = False

    def display_summary(
        self, turn: Mapping[str, object], controller: ChatRuntimeController | None,
    ) -> str | None:
        """Look up a displaced answer only for a view missing its settled message."""
        if not self.event_bound or controller is None:
            return self.summary
        try:
            failure = _failure(turn)
            kind = self.execution["result_kind"]
            matched = _matching_journal(controller, turn, failure, kind=kind) if failure and kind in _TASK_RESULTS else None
            if matched:
                _, _, identity, journal = matched
                receipt = self.execution.get("receipt")
                if (isinstance(receipt, Mapping) and receipt == journal.get("receipt")
                        and receipt.get("settlement_effect_id") == identity.effect_id
                        and journal.get("goal_id") == identity.goal_id):
                    return _original_summary(journal, receipt["turn_key"])
        except (KeyError, OSError, RuntimeError, TypeError, ValueError):
            # The event still proves recovery even when the answer cannot be shown.
            pass
        return None


def _original_summary(journal: Mapping[str, object], key: str) -> str | None:
    """Only the accepted Host field used for a normal managed Chat answer."""
    from ...control_plane.turn_driver.host_candidate import LOOPX_TURN_RESULT_SCHEMA, TEXT_LIMITS
    from ...control_plane.turn_driver.replan_successor import bounded_public_text

    host = journal.get("host_result")
    if (not isinstance(host, Mapping) or host.get("schema_version") != LOOPX_TURN_RESULT_SCHEMA
            or host.get("turn_key") != key or host.get("result_kind") not in _TASK_RESULTS
            or host["result_kind"] != journal.get("result_kind")):
        return None
    summary = bounded_public_text(host, "summary", limit=TEXT_LIMITS["summary"], required=False, errors=[])
    if summary and all(ch.isprintable() or ch in "\r\n\t" for ch in summary):
        return summary
    return None


def _original_journal(
    controller: ChatRuntimeController, turn: Mapping[str, Any], failure: Mapping[str, Any] | None, *, kind: str, status: str,
) -> tuple[Path, Path, SettlementIdentity, Mapping[str, Any]] | None:
    """Match one original task, Turn, host and Goal lifetime before reading its answer."""
    request = turn["loopx_request"]
    actor = request["actor"]
    if (turn.get("_automatic_continuation") is not True or turn.get("session_id") != actor.get("session_id")
            or turn.get("origin") != "native_loopx" or turn.get("loopx_execution") is not True):
        return None
    goal, agent = actor["goal_id"], actor["agent_id"]
    registry, root = native_goal_source(controller, goal)
    key = failure["resume_turn_key"] if failure is not None else find_loopx_turn_key_by_instance(
        root, goal_id=goal, agent_id=agent, turn_instance_id=request["turn_instance_id"],
    )
    if not key:
        return None
    journal = load_turn_journal(turn_journal_path(root, goal_id=goal, turn_key=key))
    if not journal or journal.get("status") != status or journal.get("result_kind") != kind:
        return None
    plan = journal["plan"]
    if not isinstance(plan, Mapping) or not isinstance(journal.get("host"), Mapping):
        return None
    todo = plan["transaction"]["settlement_plan"]["identity"]["todo_id"]
    if not isinstance(todo, str):
        return None
    identity = SettlementIdentity(goal, agent, todo, request["turn_instance_id"])
    goal_ref = plan.get("goal_ref")
    if ((goal_ref is not None and not isinstance(goal_ref, Mapping))
            or plan["transaction"]["settlement_plan"]["identity"] != identity.as_dict()
            or journal["turn_key"] != key or journal["host"]["kind"] != request.get("host")
            or (goal_ref or {}).get("goal_instance_id") != actor.get("goal_instance_id")):
        return None
    return registry, root, identity, journal


def same_managed_session(
    turn: Mapping[str, object], store: ChatSessionStore, *, status: str = "completed",
    session: Mapping[str, object] | None = None,
) -> bool:
    session_id = turn.get("session_id")
    request = turn.get("loopx_request")
    actor = request.get("actor") if isinstance(request, Mapping) else None
    if (not isinstance(actor, Mapping) or turn.get("status") != status
            or not isinstance(session_id, str) or actor.get("session_id") != session_id):
        return False
    try:
        if session is None:
            session = store.load_session(session_id)
        if not isinstance(session, Mapping) or any(session.get(field) != actor.get(key) for field, key in (
            ("session_id", "session_id"), ("goal_id", "goal_id"),
            ("managed_agent_id", "agent_id"), ("goal_instance_id", "goal_instance_id"),
        )):
            return False
        return True
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return False


def stopped_wait_reason(
    controller: ChatRuntimeController, store: ChatSessionStore, turn: Mapping[str, object], result: Mapping[str, object],
    *, session: Mapping[str, object] | None = None,
) -> str | None:
    """Read the original unspent wait for both presentation and thread recovery."""
    from ...control_plane.turn_driver.host_candidate import stopped_result_reason

    if (result.get("schema_version") != "loopx_turn_execution_v0" or result.get("ok") is not True
            or result.get("result_kind") != "wait" or result.get("status") != "stopped"
            or not same_managed_session(turn, store, session=session)):
        return None
    receipt, effects = result.get("receipt"), result.get("effects")
    if (not isinstance(receipt, Mapping) or not isinstance(receipt.get("turn_key"), str)
            or receipt.get("status") != "stopped"
            or receipt.get("result_kind") != "wait" or receipt.get("turn_key") != result.get("resume_turn_key")
            or not isinstance(effects, Mapping) or effects.get("quota_spent") is not False
            or type(result.get("quota_slot_spend_count")) is not int or result["quota_slot_spend_count"] != 0):
        return None
    try:
        matched = _original_journal(controller, turn, result, kind="wait", status="stopped")
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return None
    if not matched:
        return None
    _, _, identity, journal = matched
    lineage = receipt.get("lineage")
    if (journal.get("receipt") != receipt or not isinstance(lineage, Mapping)
            or any(lineage.get(k) != v for k, v in (
                ("goal_id", identity.goal_id), ("agent_id", identity.agent_id), ("todo_id", identity.todo_id)))):
        return None
    return stopped_result_reason(journal, receipt)


def _is_terminal_managed_timeout_or_untyped(
    controller: Any, store: Any, sid: str, turn: Mapping[str, Any],
) -> bool:
    if turn.get("error_code") in {"idle_timeout", "upstream_stream_timeout", "executor_timeout"}:
        return True
    nlx = (turn.get("response") or {}).get("native_loopx") if isinstance(turn.get("response"), Mapping) else None
    if isinstance(nlx, Mapping):
        if nlx.get("error_code") in {"idle_timeout", "upstream_stream_timeout", "executor_timeout"}:
            return True
        if nlx.get("result_kind") == "wait":
            # Older host-only results carry the explicit diagnostic inline.
            if "receipt" not in nlx:
                host = nlx.get("host_result")
                return isinstance(host, Mapping) and host.get("classification") == "no_typed_host_result"
            if turn.get("session_id") != sid:
                return False
            return stopped_wait_reason(controller, store, turn, nlx) == "no_typed_host_result"
    return False


def managed_thread_rotation(
    controller: Any, session: Mapping[str, Any], selected_agent: str, native_resume: str | None,
    *, stalled_turn: Mapping[str, Any] | None = None,
) -> bool:
    """Use the same evidence during scheduling and immediately before opening a replacement."""
    from ...chat.store import TERMINAL_TURN_STATES
    from ...control_plane.turn_driver.session_recovery import executor_rotation_allowed
    from ...hosts.agy.host_runtime import agy_transcript, terminal_stream_error

    if not (session.get("managed_agent_id") and selected_agent == "agy-cli" and native_resume):
        return False
    info = agy_transcript(native_resume)
    if not info:
        return False
    path, size, limit = info

    def allowed(*, require_settled: bool = False) -> bool:
        try:
            goal = session["goal_id"]
            _, root = native_goal_source(controller, goal)
            return executor_rotation_allowed(root, goal_id=goal, agent_id=session["managed_agent_id"],
                                             thread_id=native_resume, require_settled=require_settled)
        except (KeyError, TypeError, OSError, RuntimeError, ValueError):
            return False

    if size >= limit and stalled_turn is None:
        return allowed()
    timeout, errors = terminal_stream_error(path)
    short = size < max(1, limit // 3)
    if stalled_turn is not None and not errors:
        return False
    if short and not timeout and not errors:
        return False
    sid, store = str(session.get("session_id") or ""), controller.store
    try:
        if errors:
            if (session.get("upstream_thread_id") != native_resume or session.get("session_mode") != "managed_runtime"
                    or session.get("adapter_kind") != "oar_runtime"):
                return False
            stops = list(store.previous_reply_turns(sid, before_turn_id=session.get("active_turn_id"), limit=2))
            if len(stops) != 2 or (stalled_turn is not None and stops[0]["turn_id"] != stalled_turn["turn_id"]):
                return False
            for i, stop in enumerate(stops):
                if (stop.get("_managed_source_thread_id") != native_resume or stop["loopx_request"]["host"] != "oar"
                        or stopped_wait_reason(controller, store, stop, stop["response"]["native_loopx"],
                                               session=session) != "no_typed_host_result"):
                    return False
                start = datetime.fromisoformat(stop["created_at"].replace("Z", "+00:00"))
                end = datetime.fromisoformat(stop["completed_at"].replace("Z", "+00:00"))
                if not start <= errors[2 * i + 1] < errors[2 * i] <= end:
                    return False
            if (stops[0]["turn_id"] == stops[1]["turn_id"]
                    or stops[0]["response"]["native_loopx"]["resume_turn_key"]
                    == stops[1]["response"]["native_loopx"]["resume_turn_key"]):
                return False
            return allowed(require_settled=True)
        # Older timeout failures may be error rows, not completed replies.
        seen: set[str] = set()
        required = 2 if short else 1
        for row in reversed(store.messages(sid)):
            tid = row.get("turn_id") if isinstance(row, Mapping) else None
            if not isinstance(tid, str) or not tid or tid in seen:
                continue
            seen.add(tid)
            if len(seen) > 16:
                break
            turn = store.load_turn(sid, tid)
            if not isinstance(turn, Mapping):
                break
            if turn.get("status") not in TERMINAL_TURN_STATES:
                continue
            if (turn.get("origin") != "native_loopx"
                    or turn.get("_managed_source_thread_id", native_resume) != native_resume
                    or not _is_terminal_managed_timeout_or_untyped(controller, store, sid, turn)):
                return False
            required -= 1
            if not required:
                return allowed()
    except (KeyError, TypeError, OSError, RuntimeError, ValueError):
        pass
    return False


def _matching_journal(
    controller: ChatRuntimeController, turn: Mapping[str, Any], failure: Mapping[str, Any] | None,
    *, kind: str = "validated_progress",
) -> tuple[Path, Path, SettlementIdentity, Mapping[str, Any]] | None:
    matched = _original_journal(controller, turn, failure, kind=kind, status="committed")
    if not matched:
        return None
    registry, root, identity, journal = matched
    goal, agent, key = identity.goal_id, identity.agent_id, journal["turn_key"]
    inspected = inspect_loopx_turn_journal(root, goal_id=goal, agent_id=agent, turn_key=key)
    decision = inspected.get("recovery_decision")
    if (inspected.get("journal_consistent") is not True or inspected.get("journal_status") != "committed"
            or not isinstance(decision, Mapping) or decision.get("action") != "return_existing"):
        return None
    return registry, root, identity, journal


def recovered_bound_repair(controller: ChatRuntimeController, turn: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Supply a journal candidate only to the bound window check. Never publish it as progress."""
    from ...control_plane.turn_driver.execution_readback import empty_turn_effects, execution_payload

    failure = _failure(turn, read_committed=True)
    if not failure or not turn["loopx_request"].get("todo_id"):
        return None
    try:
        matched = _matching_journal(controller, turn, failure, kind="repair_required")
        if matched:
            journal = matched[3]
            return execution_payload(journal["plan"], journal, execute=True, replayed=True, effects=empty_turn_effects())
    except (KeyError, OSError, TypeError, ValueError, RuntimeError):
        return None
    return None


def _committed_no_spend_accounted(
    evidence: QuotaSettlementReadback, identity: SettlementIdentity, journal: Mapping[str, Any],
) -> bool:
    phases = journal.get("completed_phases")
    if not isinstance(phases, list) or "typed_blocked_writeback_no_spend" not in phases:
        return False
    return (
        evidence.identity.value == identity
        and evidence.delivery.failure is None
        and evidence.writeback.failure is None
        and isinstance(evidence.writeback_run, Mapping)
        and evidence.writeback_run.get("settlement_identity") == identity.as_dict()
    )


def _committed_progress(
    controller: ChatRuntimeController, turn: Mapping[str, object], failure: Mapping[str, object] | None,
    *, held: Mapping[str, object] | None = None, saved: Mapping[str, Any] | None = None,
) -> ProgressReadback | None:
    """An independent repair needs both original effects in addition to the journal."""
    from ...cli_commands.turn_settlement_probes import read_original_settlement
    from ...control_plane.turn_driver.execution_readback import empty_turn_effects, execution_payload
    from ...control_plane.turn_driver.loop_controller import ValidatedTurnReceipt

    matched = _matching_journal(controller, turn, failure)
    if not matched:
        return None
    registry, root, identity, journal = matched
    plan = journal["plan"]
    result = execution_payload(plan, journal, execute=True, replayed=True, effects=empty_turn_effects())
    original = _original_task(turn, failure if failure is not None else (saved or result))
    if failure is None and "advancement_choices" in original["request"]:
        # The journal predates the Chat reply. Forward only its selected-work
        # binding, never the work context or a synthetic model invocation.
        choice = plan["work_contract"]["action_selection_qualification"]
        original["journal_selection"] = {
            **_fields(choice, "schema_version", "state", "requested_todo_id"),
            "selected_todo": _fields(choice["selected_todo"], "todo_id"),
        }
        if saved is not None:
            original.setdefault("agent_selection", None)  # A saved result must include the choice.
    receipt = ValidatedTurnReceipt.from_execution(
        result, interrupted=failure if failure is not None and failure.get("ok") is not True else None,
        original_task=original,
        retirement={"preparation": plan["work_contract"].get("execution_preparation"), "lease": held,
                    "turn_instance_id": identity.turn_instance_id} if held is not None else None,
    )
    if receipt.settlement_effect_id != identity.effect_id:
        return None
    evidence = read_original_settlement(
        runtime_root=root, registry_path=registry, goal_ref=plan.get("goal_ref"), settlement_identity=identity,
        # A lost Chat reply has no returned execution to corroborate the
        # debit. Ask Quota to verify the committed transaction on this read.
        confirm_spend_ref=f"{identity.effect_id}#quota_spend" if failure is None else None,
    )
    # A pending Vision checkpoint still belongs to Quota. It needs no live
    # executor after a committed receipt and both original effects are proven.
    accounted = _accounted if held is not None and failure is not None else _settled
    if accounted(evidence, identity) or (failure is not None and _committed_no_spend_accounted(evidence, identity, journal)):
        return ProgressReadback(result, _original_summary(journal, journal["turn_key"]))
    return None


def _lost_reply(
    controller: ChatRuntimeController, store: ChatSessionStore, turn: Mapping[str, Any],
    *, held: Mapping[str, object] | None = None,
) -> ProgressReadback | None:
    """The Chat worker exited without returning a native receipt. Never infer a retry."""
    from ...control_plane.goals.goal_ref_validation import exact_goal_ref
    from ...control_plane.quota.settlement import read_quota_spend_precheck
    from .managed_retry import _interruption_trace, advancement_operation, choice_operation, owns_attempt

    request = turn.get("loopx_request")
    client = turn.get("client_turn_id")
    if (turn.get("status") != "failed" or turn.get("error_code") not in ("execution_worker_exited", "server_restarted")
            or turn.get("response") is not None or turn.get("_automatic_continuation") is not True
            or not isinstance(client, str) or not client.startswith("managed.advancement.")
            or not isinstance(request, Mapping) or not same_managed_session(turn, store, status="failed")):
        return None
    choices = request.get("advancement_choices")
    if "advancement_choices" in request:
        if not isinstance(choices, dict) or len(choices) < 2 or not all(isinstance(v, str) for v in choices.values()):
            return None
        slot = advancement_operation(client, choice_operation(choices))
    else:
        if not request.get("todo_id") or client.startswith("managed.advancement.choice."):
            return None
        slot = client.removeprefix("managed.")
    if not slot or not owns_attempt(request["actor"], turn, slot, choices, todo_id=None if choices else request["todo_id"]):
        return None
    events = store.recovery_events(
        turn["session_id"], turn["turn_id"], compaction_revision=turn.get("event_compaction_revision"),
    )
    if not (trace := _interruption_trace(turn, events)) or trace["interrupt_requested"]:
        return None
    # The exit may bracket delivery of the Chat event. A present receipt must
    # agree with Core, but cannot replace the journal and both Quota effects.
    results = [e["payload"] for e in events if e["kind"] == "native_loopx.result"]
    if len(results) > 1 or (results and (not isinstance(results[0], Mapping) or results[0].get("ok") is not True)):
        return None
    # A lost reply needs a confirmed debit. Reject an unpaid attempt
    # before scanning journals; only the journal can bind an unresolved choice.
    todo = held["todo_id"] if held is not None else request.get("todo_id")
    if todo is not None:
        actor = request["actor"]
        goal, instance = actor["goal_id"], actor.get("goal_instance_id")
        registry, root = native_goal_source(controller, goal)
        debit = read_quota_spend_precheck(
            root, registry_path=registry, goal_id=goal, agent_id=actor["agent_id"], todo_id=todo,
            turn_instance_id=request["turn_instance_id"],
            goal_ref=exact_goal_ref(goal, instance) if instance is not None else None,
        )
        if not debit or not debit.spend_run_present:
            return None
    recovered = _committed_progress(controller, turn, None, held=held, saved=results[0] if results else None)
    if not results or not recovered:
        return recovered
    fields = ("schema_version", "status", "result_kind", "resume_turn_key", "receipt")
    return recovered if all(results[0].get(k) == recovered.execution.get(k) for k in fields) else None


def release_settled_holds(service: Any, actor: dict[str, Any], todos: set[str]) -> bool:
    """Reconcile by exact operation, even after a restart or unrelated later replies."""
    from ...control_plane.turn_driver.lane_fence import agent_lane_lock
    from ...control_plane.work_items.task_lease import inspect_task_lease
    from ...managed_runtime.task_lease import release_execution_lease

    changed = False
    for todo in todos:
        try:
            goal, agent = actor["goal_id"], actor["agent_id"]
            registry, root = native_goal_source(service.controller, goal)
            lease = inspect_task_lease(
                registry_path=registry, runtime_root=root, goal_id=goal, todo_id=todo,
            ).get("lease")
            if not isinstance(lease, Mapping) or lease.get("status") != "active" or lease.get("owner") != actor["agent_id"]:
                continue
            key = lease["idempotency_key"]
            if not isinstance(key, str) or not key.startswith("managed-session."):
                continue
            turn = service.store.turn_for_client(actor["session_id"], "managed." + key.removeprefix("managed-session."))
            if not turn or turn["loopx_request"]["turn_instance_id"] != key:
                continue
            request = turn["loopx_request"]
            if same_managed_session(turn, service.store):
                result = turn["response"]["native_loopx"]
                if not _committed_progress(service.controller, turn, result, held=lease):
                    continue
            elif turn.get("status") == "failed":
                if not _lost_reply(service.controller, service.store, turn, held=lease):
                    continue
            else:
                continue
            with agent_lane_lock(runtime_root=root, goal_id=goal, agent_id=agent) as (_, lane):
                if lane:
                    changed |= release_execution_lease(service.controller, {**request, "todo_id": todo}, turn["turn_id"], lease)
        except (KeyError, OSError, RuntimeError, TypeError, ValueError):
            # Missing or stale evidence leaves this lease held. Never suppress independent work.
            continue
    return changed


def recovered_progress(
    store: Any, turn: Mapping[str, Any], *, controller: Any = None,
) -> Mapping[str, Any] | None:
    """Read a later native receipt for the same interrupted settlement. Never change the failed response."""
    recovered = recovered_progress_readback(store, turn, controller=controller)
    return recovered.execution if recovered else None


def recovered_progress_readback(
    store: ChatSessionStore, turn: Mapping[str, object], *, controller: ChatRuntimeController | None = None,
) -> ProgressReadback | None:
    """Keep the original execution and any independently recovered answer separate."""
    failure = _failure(turn, read_committed=controller is not None)
    if failure is None:
        try:
            return _lost_reply(controller, store, turn) if controller is not None else None
        except (KeyError, OSError, TypeError, ValueError, RuntimeError):
            return None
    request, sid, tid = turn["loopx_request"], turn.get("session_id"), turn.get("turn_id")
    if not isinstance(request, Mapping) or not isinstance(sid, str) or not isinstance(tid, str):
        return None
    actor = request.get("actor")
    if not isinstance(actor, dict):
        return None
    for event in reversed(store.events_after(sid, tid, None)):
        if event["kind"] != "native_loopx.result":
            continue
        value = event["payload"]
        if value == failure or not _failure(turn):
            # Other writeback failures are read-only. Require the original
            # committed journal and its debit, never a chat event alone.
            break
        if (not isinstance(value, Mapping) or value.get("resume_turn_key") != failure["resume_turn_key"]
                or value.get("result_kind") not in _TASK_RESULTS
                or value.get("status") != "committed"
                or value.get("ok") is not True):
            return None
        from ...control_plane.turn_driver.loop_controller import ValidatedTurnReceipt

        try:
            # A scheduler replay must pass the same original Turn check as admission.
            phase = _resume_phase(failure.get("journal_observation"))
            interrupted = failure if phase == "scheduler_apply" else None
            ValidatedTurnReceipt.from_execution(value, interrupted=interrupted, original_task=_original_task(turn, failure))
            lineage = value["receipt"]["lineage"]
            identity = SettlementIdentity(
                actor["goal_id"], actor["agent_id"], lineage["todo_id"], request["turn_instance_id"],
            )
            if (value["receipt"]["turn_key"] == failure["resume_turn_key"]
                    and value["receipt"]["settlement_effect_id"] == identity.effect_id):
                # A displaced Turn has no appended Chat answer. Only the view
                # can ask for its original text; event payloads never supply it.
                bound = event.get("session_id", sid) == sid and event.get("turn_id", tid) == tid
                return ProgressReadback(value, event_bound=bound)
        except (KeyError, ValueError, TypeError):
            return None
        return None
    if controller is not None:
        try:
            return _committed_progress(controller, turn, failure)
        except (KeyError, OSError, TypeError, ValueError, RuntimeError):
            # Unavailable proof cannot substitute an ordinary Chat failure.
            return None
    return None


def _fields(source: Mapping[str, Any], *names: str) -> dict[str, Any]:
    return {name: source[name] for name in names if name in source}


def writeback_facts(readback: QuotaSettlementReadback, bound: SettlementIdentity, attempts: Mapping[str, Any]) -> dict[str, Any]:
    basis: dict[str, Any] = {}
    basis["writeback_attempt"] = attempts.get("durable_writeback")
    basis["pending_writeback"] = readback.pending_writeback_for(bound)
    basis["observed_effects"] = {
        "writeback": readback.writeback.failure.kind.value if readback.writeback.failure else None,
        "spend": readback.spend.failure.kind.value if readback.spend.failure else None,
        "phase": readback.replay_phase.value,
        "run": None if readback.writeback_run is None else _fields(readback.writeback_run, "settlement_identity"),
        "refresh": readback.writeback_event is not None,
        "pending_spend": readback.pending_spend_for(bound),
        "state": (readback.progress or {}).get("state"),
        "completion": readback.completion_event,
        "recorded": any(row is not None for row in (readback.spend_run, readback.spend_event, readback.supersede_event)),
    }
    return basis


def _settlement_facts(
    service: Any, turn: dict[str, Any], failure: dict[str, Any], root: Path,
    *, later: list[dict[str, Any]] | None = None, revisions: Mapping[str, str] | None = None,
    review: Mapping[str, Any] | None = None, lookup_debit: bool = False,
) -> dict[str, Any] | None:
    from ...control_plane.turn_driver.loop_controller import interrupted_execution_facts, selection_facts

    request = turn["loopx_request"]
    actor = request["actor"]
    goal, agent = actor["goal_id"], actor["agent_id"]
    invocation = review is not None and turn.get("status") == "failed"
    key = failure["turn_key" if invocation else "resume_turn_key"]
    journal = load_turn_journal(turn_journal_path(root, goal_id=goal, turn_key=key))
    if not journal:
        raise ValueError("managed progress journal unavailable")
    # A completed task has retired its runnable revision. Like a rejected
    # debit it can only resume on the evidence of the original effect.
    if (revisions is not None and failure.get("result_kind") != "quota_spend_failed"
            and journal.get("result_kind") != "validated_completion"):
        from .managed_retry import advancement_operation, selected_choice_attempt

        if "advancement_choices" in request:
            if not selected_choice_attempt(turn, failure, revisions):
                return None
        elif (not isinstance(todo := request.get("todo_id"), str) or not (base := revisions.get(todo))
              or not advancement_operation(turn.get("client_turn_id"), base)):
            return None
    plan = journal["plan"]
    identity = plan["transaction"]["settlement_plan"]["identity"]
    obligation = identity.get("replan_obligation_id")
    packet: Mapping[str, Any] = {}
    if obligation:
        from ...control_plane.turn_driver.replan_successor import admitted_replan_obligation_and_packet
        from .managed_route import owns_replan

        admitted, packet = admitted_replan_obligation_and_packet(plan)
        if (not isinstance(obligation, str) or admitted.get("obligation_id") != obligation
                or (not invocation and not owns_replan(actor, turn, obligation)) or later is not None
                or (plan.get("goal_ref") or {}).get("goal_instance_id") != actor.get("goal_instance_id")):
            return None
    inspection = inspect_loopx_turn_journal(root, goal_id=goal, agent_id=agent, turn_key=key)
    contract = plan["work_contract"]
    tid = identity.get("todo_id")
    if not obligation and (not isinstance(tid, str) or not tid):
        raise ValueError("managed progress requires a task settlement")
    basis: dict[str, Any] = {
        "prior": _fields(turn, "session_id", "client_turn_id", "origin", "status", "loopx_execution",
                         "created_at", "completed_at", "_automatic_continuation", "_managed_source_thread_id"),
        "failure": _fields(failure, "ok", "schema_version", "mode", "status", "result_kind",
                           "error_code", "resume_turn_key"),
        "journal": _fields(journal, "schema_version", "goal_id", "turn_key", "status", "host", "host_attempt_count",
                           "validation_stage", "result_kind"),
        "inspection": inspection, "identity": identity,
        "selected": _fields(contract.get("selected_todo") or {}, "todo_id", "agent_id"),
        "admitted": _fields(contract.get("agent_lane_next_action") or {}, "todo_id", "agent_id", "claimed_by", "content_revision"),
        "preparation": contract.get("execution_preparation"),
    }
    basis["journal"]["task_validation"] = _fields(journal.get("task_validation") or {}, "ok", "status", "validator_kind")
    basis["journal"]["host_result_kind"] = (journal.get("host_result") or {}).get("result_kind")
    if review is not None:
        if not obligation:
            return None
        basis.update(obligation=obligation, context=(packet.get("stride_control") or {}).get("reference_context_id"),
                     current_obligation=review.get("obligation_id"),
                     current_context=(review.get("stride_control") or {}).get("reference_context_id"))
    if invocation:
        from .managed_retry import _interruption_trace

        events = service.store.recovery_events(
            turn["session_id"], turn["turn_id"], compaction_revision=turn.get("event_compaction_revision"),
        )
        if not (trace := _interruption_trace(turn, events)):
            return None
        basis["prior"].update(trace, **_fields(turn, "turn_id", "error_code"))
        basis["invocation"] = failure
        return basis
    if "status" not in failure:
        basis["failure"] = interrupted_execution_facts(failure)
    else:
        basis["failure"].update(selection_facts(failure))
    lease_failure = failure.get("error_code") == "refresh_task_lease_unavailable"
    repair_readback = lease_failure and basis["journal"]["host_result_kind"] == "repair_required"
    if not lease_failure or repair_readback:
        basis["failure"]["journal_observation"] = failure.get("journal_observation")
    if later is not None:
        basis["later"] = [_intervening(service.store, row, actor) for row in later]
    basis["journal"]["completion"] = (journal.get("writeback") or {}).get("completion")
    if journal["status"] == "committed":
        return basis
    phase = _resume_phase(inspection)
    post_write = phase in ("quota_spend", "scheduler_apply")
    if obligation and not post_write and review is None:
        return None  # The current review basis comes from the normal Quota preview.
    if post_write and not failure.get("receipt"):
        basis["journal_receipt"] = _fields(journal.get("receipt") or {}, "turn_key", "failed_phase",
                                           "settlement_effect_id", "lineage", "status", "result_kind")
    if obligation and post_write:
        basis["obligation"] = obligation
        receipt = failure.get("receipt") or {}
        basis["original_receipt"] = receipt == journal.get("receipt")
        basis["receipt"] = _fields(receipt, "turn_key", "failed_phase", "settlement_effect_id", "lineage")
        basis["failure"].update(_fields(failure, "effects", "replayed", "quota_slot_spend_count"))
    if post_write or repair_readback or later is not None or not lease_failure:
        # Observe only the original bound Quota execution. The Turn rechecks
        # its effects under the journal lock before any provider can run.
        from ...cli_commands.turn_settlement_probes import read_original_settlement
        registry, _ = native_goal_source(service.controller, goal)
        bound = SettlementIdentity(goal, agent, tid, request["turn_instance_id"], replan_obligation_id=obligation)
        if bound.as_dict() != identity:
            return None
        readback = read_original_settlement(
            runtime_root=root, registry_path=registry, goal_ref=plan.get("goal_ref"),
            settlement_identity=bound,
        )
        attempts = journal.get("effect_attempts") or {}
        if post_write:
            if phase == "scheduler_apply" or obligation:
                basis["settled"] = _settled(readback, bound)
            if phase == "scheduler_apply":
                basis["journal"].update(_fields(journal, "scheduler", "effect_attempts"))
            else:
                refusal = (journal.get("settlement_result") or {}).get("failure") or {}
                basis["spend_refusal"] = _fields(refusal, "kind", "step_kind", "effect_ref", "error_code")
                basis["attempt"] = attempts.get("quota_spend")
                basis["writeback_confirmed"] = readback.delivery.failure is None
                basis["pending_spend"] = readback.pending_spend_for(bound)
                if lookup_debit and tid and basis["pending_spend"] and "error_code" not in failure:
                    from ...control_plane.quota.unsettled_host_turn import owed_host_turn_recovery

                    # A portfolio need not select a task that already delivered.
                    # Ask Quota about the journal's original binding under lock.
                    if (plan.get("goal_ref") or {}).get("goal_instance_id") != actor.get("goal_instance_id"):
                        return None
                    basis["unsettled_host_turn_recovery"] = owed_host_turn_recovery(
                        registry_path=registry, runtime_root=root, goal_id=goal, agent_id=agent,
                        goal_ref=plan.get("goal_ref"), progress_todo_id=tid,
                    )
                if obligation and readback.spend_run is not None:
                    basis["spend_receipt_missing"] = (
                        readback.spend_event is None and readback.spend.failure is not None
                        and readback.spend.failure.kind is SettlementFailureKind.RECEIPT_MISSING
                        and readback.spend_run.get("settlement_identity") == identity
                        and readback.replay_phase is ReceiptBoundReplayPhase.SETTLEMENT_PENDING
                    )
            basis["spend_run"] = _fields(readback.spend_run or {}, "goal_id", "agent_id", "classification", "effect_ref")
            return basis
        basis.update(writeback_facts(readback, bound, attempts))
    if obligation:
        return basis
    from ...control_plane.quota.execution_preparation import progress_writeback_source
    proof = (basis.get("preparation") or {}).get("lease_proof") or {}
    row, evidence = progress_writeback_source(root, goal, tid, proof.get("expected_version"))
    basis.update(
        evidence,
        todo=_fields(row, "todo_id", "status", "claimed_by", "role", "task_class",
                     "content_revision", "completion_validation_required", "completion_turn_key"),
        validation_reason=service._validation_source(request, tid, allow_observation=True)["plan"].get("reason"),
    )
    return basis


def _resume(service: Any, turn: dict[str, Any], facts: dict[str, Any], registry: Path, root: Path) -> dict[str, Any] | None:
    from ...cli_commands.turn import handle_turn_command
    from ...cli_runtime import _build_selected_parser
    from ...managed_runtime.task_lease import task_execution_lease, task_lease_proof

    req = turn["loopx_request"]
    actor = req["actor"]
    selected = {**req, "todo_id": facts["identity"].get("todo_id")}
    key = facts["journal"]["turn_key"]
    args = _build_selected_parser("turn").parse_args([
        "turn", "run-once", "--goal-id", actor["goal_id"], "--agent-id", actor["agent_id"],
        "--project", actor["workspace_path"], "--host", "generic-cli", "--resume-turn-key", key, "--execute",
    ])
    args.host, args.session_scope = req["host"], "agent"
    if "invocation" in facts:
        # Core validates the original Todo-less replan. Any other validator or host dispatch is refused.
        args.validation_command_scope = "selected_todo"
    args.retry_failed_turn = facts["journal"]["status"] == "failed"
    if args.host == "oar":
        from ...chat.endpoint_catalog import OAR_CHAT_RUNTIME_BY_AGENT_ID
        from .steward_managed_mode import managed_session_host_for_session

        # The managed Session owns the endpoint even after adapter eviction.
        # Settlement needs its CLI route without opening a provider session.
        session = service.store.load_session(actor["session_id"])
        if not session or managed_session_host_for_session(session) != "oar":
            raise ValueError("the original managed OAR session is unavailable")
        args.oar_runtime = OAR_CHAT_RUNTIME_BY_AGENT_ID[session["executor_endpoint_id"]]["runtime_id"]

    def refuse_dispatch(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise ValueError("settlement cannot dispatch the host or launch a validator")

    def validate_saved_progress(plan: Mapping[str, Any], result: Mapping[str, Any]) -> Mapping[str, Any]:
        # Only the in-process progress check may run. A new declaration or
        # a different result cannot authorize a command on a recovery wake.
        if result.get("result_kind") != "validated_progress" or not lease:
            return refuse_dispatch()
        tracker = service.prepare_validation(selected, plan)
        if tracker.task_validator is not None or not tracker.observing_undeclared_task:
            return refuse_dispatch()
        tracker.bind_managed_access(writable=True)
        return tracker.build_validator()(plan, result)

    result: dict[str, Any] = {}
    binding = (facts["lease"], facts["lease_key"]) if "lease_key" in facts else None
    with (task_execution_lease(service.controller, selected, turn["turn_id"], recovery=True, recovery_binding=binding)
          if binding else nullcontext(None)) as lease:
        handle_turn_command(
            args, registry_path=registry, runtime_root_arg=str(root),
            output_format=lambda *_a, **_kw: "json", print_payload=lambda value, *_a: result.update(value),
            native_host_runner=refuse_dispatch,
            native_task_validator=validate_saved_progress if facts.get("validate_progress") else refuse_dispatch,
            native_spend_confirmation_only=(binding is None and "invocation" not in facts
                                            and facts.get("retry_spend") is not True),
            native_session_binding_resolver=lambda _: {
                "schema_version": "loopx_turn_session_binding_v0", "goal_id": actor["goal_id"], "agent_id": actor["agent_id"],
            },
            native_completion_lease_resolver=(lambda: {
                **task_lease_proof(service.controller, selected, lease), "expected_writeback_source": facts["writeback_source"],
            }) if lease else refuse_dispatch,
        )
    kind = facts["journal"]["host_result_kind"]
    matches = (result.get("resume_turn_key") == key
               and (result.get("receipt") or {}).get("settlement_effect_id") == facts["identity"]["effect_id"])
    if (matches and result.get("status") == "failed"
            and result.get("result_kind") == "quota_spend_failed" and result.get("ok") is False
            and result.get("error_code") in (StaleCanonicalQuotaSourceError.code, QuotaRunIndexConflict.reason_code)):
        # This check consumed its bounded attempt. The next check must
        # re-read the journal and acquire fresh admission before any debit.
        return None
    if (not matches or result.get("result_kind") != kind
            or result.get("status") != "committed" or result.get("ok") is not True
            or (kind in _TASK_RESULTS
                and not committed_steward_result_matches_request(result, selected, runtime_root=root))):
        raise ValueError("the original progress settlement has no confirmed receipt")
    return result


def _intervening(store: Any, turn: dict[str, Any], actor: dict[str, Any]) -> dict[str, Any]:
    """Project only ownership, binding and receipt identity, never messages or candidate text."""
    from .managed_retry import completed_native_execution
    from .steward_followup_reconcile import has_steward_delivery_output

    if "loopx_request" not in turn:
        return {
            **_fields(turn, "client_turn_id", "status", "session_id", "origin", "loopx_execution",
                      "_automatic_continuation", "created_at", "completed_at"),
            "delivery": has_steward_delivery_output(turn),
        }
    request = turn["loopx_request"]
    # Only the invocation chose the task. A later confirmation proves
    # settlement for the same Turn but need not repeat agent_selection.
    original = completed_native_execution(turn) or {}
    execution = recovered_progress(store, turn) or original
    receipt = execution.get("receipt")
    selection = original.get("agent_selection")
    choices = request.get("advancement_choices")
    return {
        **_fields(turn, "client_turn_id", "status", "session_id", "origin", "loopx_execution",
                  "_automatic_continuation", "created_at", "completed_at"),
        "same_actor": request.get("actor") == actor,
        "delivery": has_steward_delivery_output(turn),
        "request": _fields(request, "operation", "work_kind", "host", "turn_instance_id", "todo_id"),
        "other_work": "creation_request" in request or "registered_watch" in request,
        "choice": "advancement_choices" in request,
        "selection": selection.get("todo_id") if isinstance(selection, Mapping) else None,
        "selected_from_choices": isinstance(choices, Mapping) and isinstance(selection, Mapping)
        and isinstance(selection.get("todo_id"), str) and selection["todo_id"] in choices,
        "execution": _fields(execution, "schema_version", "ok", "mode", "status", "result_kind", "resume_turn_key"),
        "receipt": _fields(receipt, "schema_version", "ok", "status", "result_kind", "lineage", "turn_key",
                           "settlement_effect_id") if isinstance(receipt, Mapping) else None,
    }


def settle_displaced_progress(
    service: Any, actor: dict[str, Any], revisions: Mapping[str, str], history: list[dict[str, Any]],
) -> bool:
    """Recover interrupted automatic work across independent replies, newest first."""
    from .steward_followup_reconcile import has_steward_delivery_output

    for i, turn in enumerate(history):
        if turn.get("_automatic_continuation") is not True or has_steward_delivery_output(turn):
            break
        if not i or not _failure(turn):
            continue
        if _settle(service, actor, turn, history[:i], revisions=revisions):
            return True
    return False


def settle_idle_progress(service: Any, actor: dict[str, Any], *, lookup_debit: bool = False) -> bool:
    """True reserves this check for settlement. Only a committed result wakes the next operation."""
    previous = service.store.previous_reply_turn(actor["session_id"])
    later = []
    if lookup_debit and previous and previous.get("origin") == "web":
        # Keep the same bounded reply window for the locked recheck. A chat
        # can obscure a delivered task, but cannot establish its settlement.
        for previous in service.store.previous_reply_turns(actor["session_id"], limit=64):
            if previous.get("origin") != "web" or "loopx_request" in previous:
                break
            later.append(previous)
        else:
            return False
    if not previous or not (failure := _failure(previous)):
        return False
    if later and _resume_phase(failure.get("journal_observation")) != "quota_spend":
        return False
    return _settle(service, actor, previous, later, lookup_debit=lookup_debit)


def settle_interrupted_review(service: Any, actor: dict[str, Any], packet: dict[str, Any]) -> bool:
    # Both readers stop at the journal tip. Core checks the actual Turn error.
    sid = actor["session_id"]
    previous = service.store.previous_reply_turn(sid)
    if previous is None:
        previous = next(service.store.previous_reply_turns(sid, errors_only=True, limit=1), None)
    elif not _failure(previous):
        return False
    if not previous or (previous.get("loopx_request") or {}).get("actor") != actor:
        return False
    return _settle(service, actor, previous, [], review=packet)


def _settle(service: Any, actor: dict[str, Any], previous: dict[str, Any], later: list[dict[str, Any]],
            *, review: Mapping[str, Any] | None = None, revisions: Mapping[str, str] | None = None,
            lookup_debit: bool = False) -> bool:
    from .codex_context import cold_writer_busy

    store, controller = service.store, service.controller
    sid = actor["session_id"]
    if cold_writer_busy(controller, store.load_session(sid) or {}):
        return False
    tid = previous["turn_id"]
    with controller._session_adapter_lock(sid), try_execution_file_lock(
        store.turn_execution_lock_path(sid, tid), preserve_holder=True, operation="recover_managed_progress",
    ) as ownership:
        if ownership is None:
            return True  # Reserve this check. The current worker still owns the Turn.
        session = store.load_session(sid) or {}
        if (session.get("continue_goal") is not True or session.get("active_turn_id")
                or session.get("status") == "closed" or store.queued_turns(sid)):
            return False
        if later:
            # Recheck the contiguous window under the same locks as settlement.
            window = list(store.previous_reply_turns(sid, limit=len(later) + 1))
            if window != [*later, previous]:
                return False
            turn = window[-1]
        elif review is not None and previous.get("status") == "failed":
            turn = next(store.previous_reply_turns(sid, errors_only=True, limit=1), None)
            if turn != previous:
                return False
        else:
            turn = store.previous_reply_turn(sid)
            if not turn or turn["turn_id"] != tid:
                return False
        if review is not None and turn.get("status") == "failed":
            failure = _fields(store.native_result(sid, tid), "session_id", "turn_id", "upstream_turn_id",
                              "upstream_thread_id", "turn_key")
            if not isinstance(failure.get("turn_key"), str):
                return False
        else:
            failure = _failure(turn)
            if not failure or turn["loopx_request"].get("actor") != actor or recovered_progress(store, turn):
                return False
        registry, root = native_goal_source(controller, actor["goal_id"])
        try:
            facts = _settlement_facts(
                service, turn, failure, root, later=later or None, review=review, revisions=revisions,
                lookup_debit=lookup_debit,
            )
            if facts is None:
                return False
            admission = service.admit(turn["loopx_request"], progress_settlement=facts)
        except (OSError, ValueError):
            # Missing historical evidence cannot authorize a write or pin a
            # different candidate. Never suppress an error after entering Turn.
            if later or review is not None:
                return False
            raise
        if admission.get("resume_progress") is not True:
            return False
        result = _resume(service, turn, {**facts, **admission}, registry, root)
        if result is None:
            return True
        key = result["resume_turn_key"]
        saved = load_turn_journal(turn_journal_path(root, goal_id=actor["goal_id"], turn_key=key))
        if not saved or saved.get("status") != "committed":
            raise ValueError("the original progress journal is not committed")
        # Chat may need a replay of the full journal. The wake policy needs
        # the actual outcome of this invocation, including its replay flag.
        published = result
        if saved["result_kind"] not in _TASK_RESULTS:
            from ...cli_commands.turn_settlement_probes import read_original_settlement

            identity = SettlementIdentity(actor["goal_id"], actor["agent_id"], facts["identity"].get("todo_id"),
                                          turn["loopx_request"]["turn_instance_id"],
                                          replan_obligation_id=facts.get("obligation"))
            evidence = read_original_settlement(runtime_root=root, registry_path=registry,
                                                goal_ref=saved["plan"].get("goal_ref"), settlement_identity=identity)
            if (saved["result_kind"] != result["result_kind"] or saved["receipt"] != result["receipt"]
                    or not _accounted(evidence, identity)):
                raise ValueError("the original settlement has no matching receipts")
        elif "spend_run" in facts:
            # This invocation only confirmed a debit or schedule. Publish the complete
            # committed journal so consumers see the complete receipt chain.
            from ...control_plane.turn_driver.execution_readback import empty_turn_effects, execution_payload
            from ...control_plane.turn_driver.loop_controller import ValidatedTurnReceipt
            published = execution_payload(saved["plan"], saved, execute=True, replayed=True, effects=empty_turn_effects())
            ValidatedTurnReceipt.from_execution(published, original_task=_original_task(turn, failure))
        if "lease_key" not in admission and (todo := facts["identity"].get("todo_id")):
            release_settled_holds(service, actor, {todo})
        # An old reply at the tail would mask every newer request in the Chat index.
        if not later:
            store.append_message(sid, role="agent", origin="native_loopx", turn_id=tid,
                                 message_id="settled." + tid, text=saved["host_result"]["summary"])
        append_native_result(store, sid, tid, published)
        if not later:
            # The original Chat reply still records the failure. Signal only
            # after publishing the verified result for the latest turn.
            from ...managed_runtime.scheduler import wake_managed_continuation
            wake_managed_continuation(controller, sid, turn, recovered=result)
        return True

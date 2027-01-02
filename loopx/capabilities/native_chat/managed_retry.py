"""Gather original Chat and Turn evidence for managed scheduling and pre-commit recovery."""
from __future__ import annotations

import hashlib
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...control_plane.runtime.time import parse_timestamp, timestamp_age_at_least
from ...control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
from ...control_plane.turn_driver.host_failure import extract_quota_reset_seconds
from ...control_plane.turn_driver.loop_controller import (
    ScheduledTurnCheck, _interrupted_facts, direct_progress_eligible, executor_window, scheduled_turn_followups,
    turn_start_hook_facts,
)
from ...control_plane.turn_driver.recovery import inspect_loopx_turn_journal
from ...file_lock import LOCK_ACQUIRE_TIMEOUT_ERROR_CODE
from ...hosts.codex_rollout_file import codex_thread_idle_during
from ...turn_identity import MANAGED_OPERATION_ID_RE
from . import steward_monitor_turns
from .project_context import native_goal_source
from .steward_followup_reconcile import (
    _inspect_turn_native_journals,
    classify_native_payload_effects,
    has_steward_delivery_output,
)
from .steward_monitor_turns import (
    ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
    ADVANCEMENT_QUOTA_RETRY_PREFIX,
    _PRE_DISPATCH_ADVANCEMENT_ERROR_CODES,
    _is_zero_effect_pre_dispatch_failed_turn,
    is_advancement_attempt_suffix,
    numbered_retry_operations,
)

if TYPE_CHECKING:
    from .managed_history import ManagedHistory

ADVANCEMENT_PROGRESS_STEP_PREFIX = ".progress."
Recover = Callable[[str, Mapping[str, Any]], bool]
QuotaRecover = Callable[[str, str, Mapping[str, Any]], str | None]


def _is_quota_exhausted_native(native: Mapping[str, Any]) -> bool:
    if native.get("error_code") == "quota_exhausted":
        return True
    failure = native.get("host_failure")
    if isinstance(failure, Mapping) and failure.get("kind") == "quota_exhausted":
        return True
    return native.get("error_code") is None and "Individual quota reached" in str(native.get("error") or "")


def _quota_reset_seconds(native: Mapping[str, Any]) -> int | None:
    """Project only the numeric provider hint, including pre-structured receipts."""
    explicit = native.get("quota_reset_seconds")
    if type(explicit) is int and explicit > 0:
        return min(explicit, 2**53 - 1)  # Keep the wire integer exact.
    return extract_quota_reset_seconds(str(native.get("error") or ""))


@lru_cache(maxsize=128, typed=True)
def _quota_delay(reset: int | None, attempt: int) -> int:
    """Memoize the pure TS duration only, never a deadline, session or admission."""
    from ...control_plane.effect_runtime import effect_runtime_result

    delay = effect_runtime_result("quota.cooldown", {"quota_reset_seconds": reset, "quota_attempt": attempt})
    if type(delay) is not int or delay <= 0:
        raise ValueError("invalid quota cooldown duration")
    return delay


def quota_cooldown_due_ms(turn: Mapping[str, Any], *, quota_attempt: int = 1) -> int | None:
    """Return epoch ms when a quota-exhausted turn is eligible for retry, or None if not quota-exhausted."""
    native = completed_native_execution(turn)
    if not native or not _is_quota_exhausted_native(native):
        return None
    completed = parse_timestamp(turn.get("completed_at"))
    if completed is None:
        return None
    reset = _quota_reset_seconds(native)
    cooldown = _quota_delay(reset, 1 if reset is not None else quota_attempt)
    return int((completed.timestamp() + cooldown) * 1000)


def _review_needs_journal(execution: Mapping[str, Any]) -> bool:
    # Supply evidence only. The Turn controller decides whether a new review is due.
    return execution.get("result_kind") in ("validation_failed", "writeback_failed") or (
        execution.get("result_kind") == "host_failure" and isinstance(execution.get("resume_turn_key"), str)
    )


def _executor_handoffs(
    session: Mapping[str, Any], *, for_window: bool = False,
) -> Iterator[tuple[str, str, object]]:
    """Adjacent recorded executors, newest first, without skipping unknown bindings."""
    from ...control_plane.collaboration.source_chat_observation import _OPAQUE_ID
    from .steward_managed_mode import MANAGED_SESSION_EXECUTOR_HOSTS

    history = session.get("upstream_context_history") or []
    successor = session.get("agent_id")
    active = session.get("upstream_thread_id")
    # Only Core's timestamped receipt windows may span a thread rotation.
    # Immediate retry and cooldown checks still need adjacent executor records.
    if for_window:
        threads = Counter(row["thread_id"] for row in history
                          if isinstance(row, Mapping) and isinstance(row.get("thread_id"), str))
    for entry in reversed(history):
        if not isinstance(entry, Mapping):
            return
        # rotated_thread_history_changes appends context provenance only.
        # Missing timestamps alone cannot distinguish an incomplete handoff.
        if for_window and entry.keys() == {"thread_id", "manager_context_version"}:
            thread, version = entry["thread_id"], entry["manager_context_version"]
            if (isinstance(active, str) and _OPAQUE_ID.fullmatch(active)
                    and isinstance(thread, str) and _OPAQUE_ID.fullmatch(thread)
                    and not threads[active] and threads[thread] == 1
                    and (version is None or type(version) is int and version >= 0)):
                continue
        source = entry.get("agent_id")
        yield (MANAGED_SESSION_EXECUTOR_HOSTS.get(source, ""),
               MANAGED_SESSION_EXECUTOR_HOSTS.get(successor, ""), entry.get("handoff_at"))
        successor = source


def _retry_across_executors(
    store: Any, actor: Mapping[str, Any], original: Mapping[str, Any], current: Mapping[str, Any] | None,
) -> bool:
    """Recognize an adjacent recorded transition, including after subsequent handoffs."""
    from .steward_managed_mode import MANAGED_SESSION_EXECUTOR_HOSTS, managed_session_host_for_session

    if original.get("actor") != actor or original.get("host") not in MANAGED_SESSION_EXECUTOR_HOSTS.values():
        return False
    if current is not None and {**original, "host": current.get("host")} != current:
        return False
    session = store.load_session(actor["session_id"]) or {}
    target_host = current.get("host") if current is not None else managed_session_host_for_session(session)
    if current is None and original["host"] == target_host:
        return False
    return any(source and target and (source, target) == (original["host"], target_host)
               for source, target, _ in _executor_handoffs(session))


def session_quota_due_ms(
    controller: Any, session: Mapping[str, Any], actor: Mapping[str, Any], history: list[dict[str, Any]],
) -> int | None:
    """Count adjacent refusals across fresh work slots. Quota owns the delay and provider hints."""
    if not history or not _is_quota_exhausted_native(completed_native_execution(history[0]) or {}):
        return None
    latest = history[0]
    request = latest["loopx_request"]
    if _retry_across_executors(controller.store, actor, request, None):
        return None
    thread = session.get("upstream_thread_id")
    attempts = 0
    for turn in history:
        prior = turn["loopx_request"]
        native = completed_native_execution(turn) or {}
        if (not thread or turn.get("_managed_source_thread_id") != thread
                or prior.get("actor") != actor or prior.get("host") != request.get("host")
                or native.get("error_code") != "quota_exhausted" or native.get("replayed") is True):
            break
        attempts += 1
    due = quota_cooldown_due_ms(latest, quota_attempt=max(1, attempts))
    now = time.time_ns() // 1_000_000
    if (due is not None and due <= now
            and request.get("host") == "codex-app-server" and session.get("agent_id") == "codex"
            and not session.get("managed_subscription")):
        from .codex_adapter import CodexAppServerAdapter

        # The scheduler already honors this deadline. No Turn, journal,
        # thread resume or task input is needed to check a known refusal.
        home = session.get("codex_home") or controller.codex_home
        if not home or not CodexAppServerAdapter.quota_recovered(codex_bin=controller.codex_bin, codex_home=Path(home)):
            return now + _quota_delay(None, 1) * 1000
    return due


def _selector_event(native: Mapping[str, Any]) -> bool:
    # Preserve the event boundary before projecting away provider prose. Core
    # decides whether a proposed ID ever became a binding.
    choice, effects = native.get("agent_selection"), native.get("effects")
    return (
        isinstance(choice, Mapping)
        and (choice.get("host_invoked") is True
             or (choice.get("host_invoked") is False and isinstance(effects, Mapping)
                 and effects.get("state_written") is True))
        and set(native) <= {
            "ok", "schema_version", "mode", "error", "effects", "effects_scope", "agent_selection",
            "turn_start_capability_hook_dispatch", "error_code", "selection_required", "turn_instance_id",
            "action_portfolio", "selection_rejection",
        }
    )


def stale_selection(result: Mapping[str, Any]) -> bool:
    """A read-only proposal, never permission to dispatch or to repeat work."""
    return (result.get("error_code") == StaleCanonicalQuotaSourceError.code
            and result.get("ok") is False and result.get("effects_scope") == "current_invocation"
            and _selector_event(result) and isinstance(result["agent_selection"].get("todo_id"), str)
            and bool(result["agent_selection"]["todo_id"])
            and result.get("effects") == dict(host_invoked=True, state_written=False,
                                               quota_spent=False, scheduler_acknowledged=False))


def _unbound_choice(operation: str, turn: Mapping[str, Any]) -> bool:
    if not operation.startswith("advancement.choice.") or turn.get("_automatic_continuation") is not True:
        return False
    native = completed_native_execution(turn) or {}
    selection = native.get("agent_selection")
    return (turn.get("status") == "interrupted" or (
        native.get("ok") is False and isinstance(selection, Mapping)
        and (selection.get("todo_id") is None or _selector_event(native))))


def _quota_exhausted_unbound_choice(operation: str, turn: Mapping[str, Any]) -> bool:
    native = completed_native_execution(turn) or {}
    return _unbound_choice(operation, turn) and _is_quota_exhausted_native(native)


def retry_candidate(
    store: Any, actor: Mapping[str, Any], operation: str, prior: Mapping[str, Any],
    recover: Recover | None, *, observe_client: Callable[[str], None] | None = None,
) -> tuple[str | None, Mapping[str, Any]]:
    """Use the same stable suffix across polls and restarts, including after a successful retry."""
    from .managed_progress import _failure as interrupted_progress

    native = (prior.get("response") or {}).get("native_loopx") or {}
    preparing = prior.get("status") == "failed" and prior.get("error_code") in {
        "model_auth_unavailable", "runtime_error", "execution_worker_exited",
    }
    selecting = _unbound_choice(operation, prior)
    if not preparing and not selecting and (prior.get("status") != "completed" or native.get("ok") is not False
            or not (native.get("error_code") in (LOCK_ACQUIRE_TIMEOUT_ERROR_CODE, StaleCanonicalQuotaSourceError.code,
                                                 "stale_goal_authority")
                    or native.get("result_kind") == "host_failure")):
        return None, prior
    if operation.endswith((ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX, ADVANCEMENT_ADMISSION_RETRY_SUFFIX)):
        return None, prior
    # Preparing the adapter can fail before the worker starts. Keep this
    # separate from the single native attempt, including across a restart.
    suffixes = [ADVANCEMENT_ADMISSION_RETRY_SUFFIX]
    if not preparing:
        suffixes.insert(0, ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX)
    options = {"observe_client": observe_client} if observe_client is not None else {}
    attempts = [(operation, prior)]
    for suffix in suffixes:
        operation, previous = attempts[-1]
        retry = operation + suffix
        existing = store.turn_for_client(actor["session_id"], "managed." + retry, **options)
        if existing is None:
            if recover and MANAGED_OPERATION_ID_RE.fullmatch(retry) and all(recover(key, turn) for key, turn in attempts):
                return retry, previous
            return None, previous
        expected = {**previous["loopx_request"], "turn_instance_id": "managed-session." + retry}
        # Compare adjacent attempts. An already admitted retry may be the
        # first one in the registered checkout. Never switch back after it.
        if (existing.get("loopx_request") != expected and operation.startswith("advancement.")
                and previous.get("_automatic_continuation", "advancement_choices" in expected) is True
                and existing.get("_automatic_continuation") is True
                and existing.get("loopx_request") == {**expected, "actor": actor}):
            original = retained_choice_owner(store, store.load_session(actor["session_id"]) or {}, actor, previous)
            if original != actor and expected.get("actor") == original:
                expected["actor"] = actor
        actual = existing.get("loopx_request")
        receiver_choice = selecting and existing.get("status") == "completed" and _unbound_choice(retry, existing)
        across = ((actual != expected or receiver_choice) and isinstance(actual, Mapping) and operation.startswith("advancement.")
                and previous.get("_automatic_continuation") is True and existing.get("_automatic_continuation") is True
                and _retry_across_executors(store, actor, expected, actual))
        if across and isinstance(actual, Mapping):
            expected["host"] = actual["host"]
        if (existing.get("session_id") != actor["session_id"] or existing.get("origin") != "native_loopx"
                or existing.get("client_turn_id") != "managed." + retry or existing.get("loopx_request") != expected):
            raise ValueError("the prior managed retry has a different original request")
        # A handoff can consume the first retry before the receiver has
        # picked a Todo. Both attempts must independently pass admission.
        auth_failed = existing.get("status") == "failed" and existing.get("error_code") == "model_auth_unavailable"
        quota_selection = (
            selecting and receiver_choice
            and _quota_exhausted_unbound_choice(operation, previous)
            and _quota_exhausted_unbound_choice(retry, existing)
        )
        existing_native = completed_native_execution(existing) or {}
        if suffix == ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX:
            # Discover both selectors on the previous host. Core still
            # checks each attempt and the handoff before admitting work.
            prior_executor_failure = (
                existing_native.get("ok") is False
                and (receiver_choice or existing_native.get("result_kind") == "host_failure")
                and isinstance(actual, Mapping)
                and _retry_across_executors(store, actor, actual, None)
            )
            if (receiver_choice and across) or auth_failed or quota_selection or prior_executor_failure:
                attempts.append((retry, existing))
                continue
        if (operation.startswith("replan.") and existing.get("_automatic_continuation") is True
                and (_review_needs_journal(existing_native)
                     or (suffix == ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX and existing.get("status") == "failed"
                         and existing.get("error_code") == "resume_failed"))):
            # A failed preparation still belongs to this review slot. Let
            # its owner distinguish backoff from an executed review.
            return None, existing
        if (operation.startswith("monitor.") and expected.get("registered_watch")
                and (existing_native.get("result_kind") == "host_failure"
                     or (existing_native.get("result_kind") == "validation_failed"
                         and existing_native.get("validation_stage") == "host_result_contract"))):
            # This attempt cannot be retried again. Its own receipt must qualify
            # separately before a later observation window may open.
            return None, existing
        if (suffix in (ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX, ADVANCEMENT_ADMISSION_RETRY_SUFFIX)
                and receiver_choice
                and (_is_quota_exhausted_native(existing_native)
                     or existing_native["agent_selection"].get("todo_id") is not None)):
            # Bounded pre-commit/admission retries hit quota or an unbound selection refusal;
            # hand the verified unbound attempt to numbered .quota-retry.<N> recovery.
            return None, existing
        if (suffix == ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX
                and operation.startswith("advancement.")
                and existing.get("_automatic_continuation") is True
                and (
                    (existing.get("status") == "failed"
                     and existing.get("error_code") in _PRE_DISPATCH_ADVANCEMENT_ERROR_CODES)
                    or (not operation.startswith("advancement.choice.")
                        and (existing_native.get("error_code") == LOCK_ACQUIRE_TIMEOUT_ERROR_CODE
                             or _is_quota_exhausted_native(existing_native)
                             or interrupted_progress(existing) is not None))
                )):
            # The retry slot is occupied. Let Core check its original settlement
            # or delayed recovery before considering any further work.
            return None, existing
        if existing.get("status") in {"failed", "interrupted"} or (
                existing.get("status") == "completed"
                and ((existing.get("response") or {}).get("native_loopx") or {}).get("ok") is not True):
            raise ValueError("the managed attempt exhausted its single pre-commit retry")
        return None, existing
    return None, prior


def _zero_write_hook_rows(native: Mapping[str, Any]) -> bool:
    """Never submit a zero-write preflight if its event rows contradict that claim."""
    if "turn_start_capability_hook_dispatch" not in native:
        return True
    dispatch = native["turn_start_capability_hook_dispatch"]
    rows = dispatch.get("results") if isinstance(dispatch, Mapping) else None
    return isinstance(rows, list) and all(
        isinstance(row, Mapping) and row.get("external_writes_performed") is False
        and row.get("local_private_state_mutated") is False for row in rows
    )


def _intact_opening(events: list[Any]) -> bool:
    return all(row.get("sequence") == i and row.get("event_id") == str(i)
               and "step_outcomes" not in row for i, row in enumerate(events, 1))


def _preparation_trace(events: list[Any], tail: list[str], result: Mapping[str, Any]) -> bool:
    """Require an intact Core opening or the complete persisted manager opening."""
    kinds = [row.get("kind") for row in events]
    if kinds == ["turn.queued", "agent.phase", *tail]:
        if events[1].get("payload") != {"phase": "native_loopx_preparation"}:
            return False
    elif kinds == ["turn.queued", "agent.phase", "manager.context", *tail]:
        phase = events[1].get("payload")
        if not isinstance(phase, Mapping) or phase.get("phase") != "manager_context":
            return False
    else:
        return False
    return events[-2].get("payload") == result and _intact_opening(events)


def _only_selection_or_preparation(
    events: list[Any], result: Mapping[str, Any], *, interrupted: bool = False,
) -> bool:
    tail = (["turn.interrupt_requested", "native_loopx.result", "turn.interrupted"] if interrupted
            else ["native_loopx.result", "turn.completed"])
    return (_preparation_trace(events, tail, result)
            and (not interrupted or all(events[i].get("payload") == {} for i in (0, -3, -1))))


def _oar_prestart_input_refusal(
    prior: Mapping[str, Any], events: list[Any], result: Mapping[str, Any],
) -> bool:
    """Verify OAR rejected an oversized prompt before any runtime turn started."""
    return (
        result.get("ok") is False and result.get("status") == "failed"
        and result.get("result_kind") == "host_failure" and result.get("error_code") == "input_too_large"
        and _oar_launch_events(prior, events, result)
        and str(events[-3]["payload"].get("label") or "").startswith("正在连接 ")
    )


def _oar_launch_events(prior: Mapping[str, Any], events: list[Any], result: Mapping[str, Any]) -> bool:
    """Bind the launch trace. This does not establish whether the model ran."""
    request = prior.get("loopx_request")
    upstream = prior.get("upstream_turn_id")
    if (not isinstance(request, Mapping) or request.get("host") != "oar"
            or prior.get("delta_count") != 0 or not isinstance(upstream, str) or not upstream):
        return False
    if not _preparation_trace(events, ["turn.started", "agent.phase", "native_loopx.result", "turn.completed"], result):
        return False
    start, phase = events[-4].get("payload"), events[-3].get("payload")
    return (isinstance(start, Mapping) and start.get("upstream_turn_id") == upstream
            and set(start) <= {"upstream_turn_id", "sandbox_policy"}
            and isinstance(phase, Mapping) and set(phase) == {"label"})


def _settled_selection_events(
    store: Any, turn: Mapping[str, Any], failure: Mapping[str, Any], *,
    following: Mapping[str, Any] | None, actor: Mapping[str, Any], choices: Mapping[str, str], root: Path,
) -> bool:
    """Only a previously settled successor can corroborate a legacy compacted choice."""
    from .steward_turn_common import committed_steward_result_matches_request

    revision = turn.get("event_compaction_revision")
    events = store.recovery_events(turn["session_id"], turn["turn_id"], compaction_revision=revision)
    if (not events or events[-1].get("payload") != {"response": turn["response"]}
            or "step_outcomes" in events[-1]):
        return False
    if _only_selection_or_preparation(events, failure):
        return True
    # Older cleanup dropped the display phase before manager.context. Never
    # infer a first continuation or a retry from a gap in the event log.
    if (not following or not revision or following.get("_automatic_continuation") is not True
            or [row.get("kind") for row in events] != [
                "turn.queued", "manager.context", "native_loopx.result", "turn.completed",
            ] or events[2].get("payload") != failure
            or any(row.get("sequence") != seq or row.get("event_id") != str(seq)
                   for row, seq in zip(events, (1, 3, 4, 5), strict=True))):
        return False
    end = parse_timestamp(following.get("completed_at"))
    if not end or int(end.timestamp() * 1_000_000_000) >= revision[2]:
        return False
    result = completed_native_execution(following)
    selection = result.get("agent_selection") if result else None
    selected = selection.get("todo_id") if isinstance(selection, Mapping) else None
    request = following.get("loopx_request")
    return (
        isinstance(selected, str) and selected in choices and isinstance(request, Mapping)
        and request.get("actor") == actor and request.get("advancement_choices") == choices
        and following.get("session_id") == actor["session_id"] and following.get("origin") == "native_loopx"
        and committed_steward_result_matches_request(result, {**request, "todo_id": selected}, runtime_root=root)
    )


def _launch_keys(root: Path, request: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """A governance Turn can be durable before the primary Turn exists."""
    from ...control_plane.turn_driver.journal_store import find_loopx_turn_keys_by_instance

    actor, instance = request["actor"], request["turn_instance_id"]
    replan = instance + ".replan"
    keys = find_loopx_turn_keys_by_instance(
        root, goal_id=actor["goal_id"], agent_id=actor["agent_id"], turn_instance_ids=[instance, replan],
    )
    return keys[instance], keys[replan]


def _refused_launch_facts(
    registry: Path, root: Path, request: Mapping[str, Any], key: str,
) -> dict[str, Any] | None:
    """Correlate a refused launch with its exact Turn and independent settlement readback."""
    from ...cli_commands.turn_settlement_probes import read_original_settlement
    from ...control_plane.effect_program import SettlementIdentity
    from ...control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path

    actor = request["actor"]
    goal, agent = actor["goal_id"], actor["agent_id"]
    instance = request["turn_instance_id"]
    try:
        if _launch_keys(root, request) != (key, None):
            return None
        journal = load_turn_journal(turn_journal_path(root, goal_id=goal, turn_key=key))
        if (not journal or journal["turn_key"] != key or journal["host"]["kind"] != request["host"]
                or journal["host"]["executable"] != "built-in" or journal.get("host_attempt_usage") != {}):
            return None
        plan = journal["plan"]
        bound = SettlementIdentity(goal, agent, request["todo_id"], instance)
        if (plan["transaction"]["settlement_plan"]["identity"] != bound.as_dict()
                or (plan.get("goal_ref") or {}).get("goal_instance_id") != actor.get("goal_instance_id")):
            return None
        evidence = read_original_settlement(
            runtime_root=root, registry_path=registry, goal_ref=plan.get("goal_ref"), settlement_identity=bound,
        )
        if evidence.identity.value != bound or evidence.replay_phase is None:
            return None
        return {
            "turn_key": key, "attempts": journal["host_attempt_count"],
            "result_present": any(k in journal for k in (
                "host_result", "host_failure", "host_session_candidate", "native_revert_anchor",
                "task_validation", "receipt", "effect_attempts", "settlement_result", "controller_observation",
            )),
            "settlement_phase": evidence.replay_phase.value,
            "recorded": any(row is not None for row in (
                evidence.writeback_run, evidence.writeback_event, evidence.spend_run, evidence.spend_event,
                evidence.completion_event, evidence.supersede_event,
            )),
        }
    except (KeyError, OSError, TypeError, ValueError, RuntimeError):
        return None


def _retry_observation(
    prior: Mapping[str, Any], projected: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    # Omit raw prompts, hook dispatches, message bodies and provider diagnostics.
    observed = {key: prior.get(key) for key in (
        "session_id", "client_turn_id", "origin", "loopx_execution", "status", "loopx_request",
        "delta_count", "upstream_turn_id", "created_at", "started_at", "first_event_at", "error_code", "completed_at",
    )}
    observed["has_error"] = prior.get("error") is not None
    observed["response"] = {"native_loopx": projected} if projected is not None else None
    # Retaining an ambiguous wait and authorizing a retry require
    # different evidence. Do not infer automatic origin from a caller ID.
    if "_managed_source_thread_id" in prior:
        observed["accepted_thread_id"] = prior["_managed_source_thread_id"]
    if "_automatic_continuation" in prior:
        observed["automatic_advancement"] = prior["_automatic_continuation"] is True
    return observed


def _retry_result(native: Mapping[str, Any], *, quota_worker: bool = False) -> dict[str, Any]:
    projected = {k: native[k] for k in (
        "ok", "schema_version", "mode", "status", "result_kind", "replayed", "effects", "effects_scope",
        "error_code", "agent_selection", "receipt", "resume_turn_key", "quota_slot_spend_count",
        "selection_required", "selection_rejection", "turn_instance_id",
    ) if k in native}
    if quota_worker and "host_failure" in native:
        projected["host_failure"] = native["host_failure"]
    projected.update(turn_start_hook_facts(native, retry=True))
    return projected


def _handoff_attempt(controller: Any, session: Mapping[str, Any], prior: Mapping[str, Any],
                     root: Path, actor: Mapping[str, Any]) -> dict[str, Any] | None:
    request = prior.get("loopx_request")
    response = prior.get("response")
    if (not isinstance(request, Mapping) or request.get("actor") != actor or not isinstance(response, Mapping)
            or set(response) - {"schema_version", "message", "proposals", "gate", "native_loopx"}
            or response.get("proposals") or response.get("gate") or "upstream_turn_id" not in prior
            or prior.get("execution_dispatch") is not None or prior.get("native_context_preparation") is not None):
        return None
    native = response.get("native_loopx")
    if (not isinstance(native, Mapping)
            or set(native) - {"ok", "schema_version", "mode", "error", "error_code", "effects", "effects_scope",
                              "resume_turn_key", "journal_ref", "turn_start_capability_hook_dispatch"}):
        return None
    key = native.get("resume_turn_key")
    if ("resume_turn_key" in native and not isinstance(key, str)) or ("journal_ref" in native and not key):
        return None
    events = controller.store.recovery_events(
        session["session_id"], prior["turn_id"], compaction_revision=prior.get("event_compaction_revision"))
    if (not _only_selection_or_preparation(events, native) or events[-1].get("payload") != {"response": response}
            or events[0].get("payload") != {} or not _zero_write_hook_rows(native)):
        return None
    journal = _attempt_journal(root, request, prior, key)
    return {"prior": _retry_observation(prior, _retry_result(native)), "journal": journal}


def unstarted_handoff_review(controller: Any, session: Mapping[str, Any], turns: list[dict[str, Any]]) -> bool:
    """Bind every local completion to the same review and the current checkout."""
    from .conversation_bindings import ChatConversationBindings
    from .managed_worktree import observed_worktree
    from ...agent_registry import load_goal_from_registry
    from ...control_plane.goals.activation import goal_is_stopped
    from .steward_managed_mode import _registered_goal_identity

    # Core writes UTC timestamps. The typed owner independently checks their order.
    if not turns:
        return False
    ordered = sorted(turns, key=lambda turn: turn["created_at"])
    request = ordered[0]["loopx_request"]
    registry, root = native_goal_source(controller, session["goal_id"])
    if root is None or not root.is_dir():
        return False
    goal = load_goal_from_registry(registry, session["goal_id"])
    checkout = observed_worktree(controller.store, session)
    actor = request["actor"]
    if actor.get("goal_id") != session["goal_id"] or actor.get("agent_id") != session["managed_agent_id"]:
        return False
    attempts = [_handoff_attempt(controller, session, turn, root, actor) for turn in ordered]
    if None in attempts:
        return False
    result = ChatConversationBindings._core("collaboration.session.managed_turn.admit", {
        "session": session, "request": request, "goal": _registered_goal_identity(goal),
        "goal_active": bool(goal and goal.get("status") == "active" and not goal_is_stopped(goal)),
        **({"observed_worktree": str(checkout)} if checkout else {}),
        "preflight_observation": {"attempts": attempts},
    })
    return result.get("unstarted") is True


def _interruption_trace(prior: Mapping[str, Any], events: list[Any]) -> dict[str, Any] | None:
    # Only a contiguous trace through terminalization can attest that Stop
    # was absent. Match the native start to the durable Chat binding as well.
    if (not events or events[0].get("kind") != "turn.queued" or not _intact_opening(events)
            or events[-1].get("kind") != "turn." + str(prior.get("status"))):
        return None
    terminal = events[-1].get("payload")
    if not isinstance(terminal, Mapping) or ("error_code" in terminal and terminal["error_code"] != prior.get("error_code")):
        return None
    upstream = prior.get("upstream_turn_id")
    starts = [row.get("payload") for row in events if row.get("kind") == "turn.started"]
    if upstream is None:
        if starts:
            return None
    elif (not isinstance(upstream, str) or not upstream or len(starts) != 1
          or not isinstance(starts[0], Mapping) or starts[0].get("upstream_turn_id") != upstream):
        return None
    return {"upstream_turn_id": upstream, "interrupt_requested": any(
        row.get("kind") == "turn.interrupt_requested" for row in events
    )}


def _quota_worker_trace(prior: Mapping[str, Any], events: list[Any], result: Mapping[str, Any]) -> bool:
    """Corroborate the refusal with the original opening and terminal records."""
    if (not events or events[-1].get("payload") != {"response": prior.get("response")}
            or events[0].get("payload") != {} or "upstream_turn_id" not in prior):
        return False
    if prior["upstream_turn_id"] is None:
        return _only_selection_or_preparation(events, result)
    request = prior.get("loopx_request")
    if not isinstance(request, Mapping) or request.get("host") != "codex-app-server":
        return _oar_launch_events(prior, events, result)
    # Codex records the initial input even on a refusal. Extra items, steps,
    # steering, output and incomplete logs all leave the worker unresolved.
    phases = events[3:-2]
    if (len(phases) < 3 or not _interruption_trace(prior, events)
            or not _preparation_trace(events, ["turn.started", *["agent.phase"] * len(phases),
                                               "native_loopx.result", "turn.completed"], result)):
        return False
    for row in phases:
        payload = row.get("payload")
        if not isinstance(payload, Mapping) or set(payload) - {"method", "label", "retry"}:
            return False
    return [row["payload"].get("method") for row in phases] == [
        "turn/started", "item/started", "item/completed", *["error"] * (len(phases) - 3),
    ]


def _preparation_failure(prior: Mapping[str, Any], events: list[Any], *, native: bool = False) -> bool:
    kinds = ["turn.queued", "agent.phase", "turn.failed"] if native else ["turn.queued", "turn.failed"]
    return (prior.get("response") is None and "execution_dispatch" not in prior
            and [e.get("kind") for e in events] == kinds
            and (not native or events[1].get("payload") == {"phase": "native_loopx_preparation"})
            and _intact_opening(events) and events[0].get("payload") == {}
            and isinstance(events[-1].get("payload"), Mapping)
            and events[-1]["payload"].get("error_code") == prior.get("error_code"))


def bind_held_review(request: dict[str, Any], proof: dict[str, str]) -> None:
    """Initial submission and recovery must reconstruct the same persisted request."""
    request["idle_delegation" if "frontier_revision" in proof else "held_frontier_bypass"] = proof


def recovery_probe(
    service: Any, actor: dict[str, Any], *, todo_id: str | None = None,
    watch: dict[str, Any] | None = None, choices: dict[str, str] | None = None,
    obligation: str | None = None, review: dict[str, str] | None = None,
) -> Recover:
    """The adapter observes the existing records. Managed admission decides whether to proceed."""
    def probe(operation: str, prior: Mapping[str, Any]) -> bool:
        from .managed_goal_continuation import record_check

        sid = actor["session_id"]
        # A watch folds several windows. Report only its final disposition.
        if watch is None:
            record_check(service.controller, sid, "admission_failed")
        if todo_id and not (choices or watch or obligation) and _is_quota_exhausted_native(completed_native_execution(prior) or {}):
            return False  # quota_recovery_probe reads this worker's journal and events once.
        due_ms = quota_cooldown_due_ms(prior)
        if due_ms is not None and due_ms > time.time_ns() // 1_000_000:
            if watch is None:
                record_check(service.controller, sid, "scheduled", next_eligible_at_ms=due_ms)
            return False
        cooldown = steward_monitor_turns.ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS
        cooled = timestamp_age_at_least(prior.get("completed_at"), cooldown, now=None)
        if has_steward_delivery_output(prior) or not prior.get("turn_id"):
            return False
        if not cooled and not (choices and stale_selection(completed_native_execution(prior) or {})
                               and timestamp_age_at_least(prior.get("completed_at"), 0, now=None)):
            return False
        request = service._request(sid, actor["agent_id"], operation, todo_id)
        if watch is not None:
            request["registered_watch"] = watch
        if choices is not None:
            request["advancement_choices"] = choices
        if review is not None:
            bind_held_review(request, review)
        if actor != request["actor"]:
            return False
        submitted = prior.get("loopx_request")
        if not isinstance(submitted, Mapping):
            return False
        if submitted != request and not _retry_across_executors(service.store, actor, submitted, request):
            # Re-observe the registered checkout. The prior request stays
            # untouched so the admission owner can compare both identities.
            original = retained_choice_owner(service.store, service.store.load_session(sid) or {}, actor, prior)
            if submitted != {**request, "actor": original}:
                return False
        events = service.store.recovery_events(
            sid, prior["turn_id"], compaction_revision=prior.get("event_compaction_revision"),
        )
        preparing = prior.get("status") == "failed"
        interrupted = prior.get("status") == "interrupted"
        native = (prior.get("response") or {}).get("native_loopx") or {}
        if interrupted:
            if (not choices or prior.get("response") is not None or len(events) < 2
                    or not isinstance(events[-2].get("payload"), Mapping)):
                return False
            native = events[-2]["payload"]
        selection_only = bool(choices and _selector_event(native))
        refused = (native.get("error_code") == "stale_goal_authority" and bool(todo_id)
                   and not preparing and choices is None and watch is None and obligation is None)
        oar_input_refused = (
            not preparing and not interrupted and not selection_only and not refused
            and _oar_prestart_input_refusal(prior, events, native)
        )
        # A missing/extra event or any upstream start leaves the original attempt in place.
        if preparing:
            if not _preparation_failure(prior, events):
                return False
        elif (not (oar_input_refused or _only_selection_or_preparation(events, native, interrupted=interrupted))
              or (not selection_only and (interrupted or not _zero_write_hook_rows(native)
                  or classify_native_payload_effects(native) != ("unknown" if refused else "zero_write")))
              or (not interrupted and events[-1].get("payload") != {"response": prior.get("response")})):
            return False
        registry, root = native_goal_source(service.controller, actor["goal_id"])
        if root is None:
            return False
        key = native.get("resume_turn_key")
        launch = None
        if refused:
            if (not isinstance(key, str) or registry is None or
                    (launch := _refused_launch_facts(registry, root, request, key)) is None):
                return False
            journal = "unknown"  # Never reclassify an interrupted journal as a terminal failure.
        else:
            journal = _attempt_journal(root, request, prior, key)
        inspection = None
        idle_thread = None
        if key and (launch or ((obligation or oar_input_refused) and journal == "zero_write")):
            inspection = inspect_loopx_turn_journal(root, goal_id=actor["goal_id"],
                agent_id=actor["agent_id"], turn_key=key, retry_failed=True)
            if launch or obligation:
                session = service.store.load_session(sid) or {}
                thread, home = session.get("upstream_thread_id"), session.get("codex_home")
                preceding = None
                if launch:
                    # A warm adapter may not need preparation on this Turn. In that
                    # case bind its adjacent reply to the last completed native task.
                    anchor = prior
                    if "native_context_preparation" not in prior:
                        anchor = service.store.previous_reply_turn(sid, before_turn_id=prior["turn_id"]) or {}
                        preceding = anchor.get("upstream_turn_id")
                        if anchor.get("status") != "completed" or not isinstance(preceding, str) or not preceding:
                            return False
                    prepared = anchor.get("native_context_preparation")
                    if (not isinstance(prepared, Mapping)
                            or prepared.get("schema_version") != "codex_native_context_preparation_v0"
                            or prepared.get("planned_method") != "thread/resume"):
                        return False
                    launch["source_thread_id"] = prepared.get("source_thread_id")
                start, end = parse_timestamp(prior.get("created_at")), parse_timestamp(prior.get("completed_at"))
                try:
                    if (thread and home and start and end and codex_thread_idle_during(
                            Path(home), thread_id=thread, started_at=start, completed_at=end,
                            preceding_turn_id=preceding)):
                        idle_thread = thread
                except (OSError, ValueError):
                    # Rotation, a partial write or a read timeout leaves dispatch unknown.
                    idle_thread = None
        projected = _retry_result(native)
        observed = _retry_observation(prior, None if preparing or interrupted else projected)
        source = None
        selection_quota_recovery = False
        if selection_only and operation.endswith(ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX):
            source_operation = operation.removesuffix(ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX)
            first = service.store.turn_for_client(sid, "managed." + source_operation)
            if not first:
                return False
            if _unbound_choice(source_operation, first):
                source = {k: first.get(k) for k in (
                    "session_id", "client_turn_id", "origin", "loopx_request", "completed_at")}
                selection_quota_recovery = (
                    _quota_exhausted_unbound_choice(source_operation, first)
                    and _quota_exhausted_unbound_choice(operation, prior)
                )
            else:
                # The original selection reached a worker. Supply its own
                # journal, never the empty journal of the later selector.
                failed = _owned_execution(actor, first, source_operation, choices)
                key = failed.get("resume_turn_key")
                if not isinstance(key, str) or not key:
                    return False
                source = _retry_observation(first, _retry_result(failed, quota_worker=True))
                source["journal"] = _attempt_journal(root, first["loopx_request"], first, key)
                source["inspection"] = inspect_loopx_turn_journal(
                    root, goal_id=actor["goal_id"], agent_id=actor["agent_id"], turn_key=key, retry_failed=True,
                )
        # Older Turn errors lost the code between selection and claim. A
        # missing journal alone cannot rule out an already committed claim.
        if (selection_only and "error_code" not in native and native["agent_selection"].get("todo_id")
                and journal == "absent" and not interrupted):
            try:
                claim, receipt = service.read_native_claim_receipt(actor["goal_id"], prior["turn_id"])
            except (ValueError, RuntimeError, OSError):
                return False
            observed["claim_missing"] = (
                receipt.get("status") == "missing" and receipt.get("operation_id") == claim
                and receipt.get("goal_id") == actor["goal_id"] and receipt.get("decision_read_from_provider") is True
                and receipt.get("legacy_fallback_used") is False
            )
        result = service.admit(request, continuation_retry={"prior": observed, "cooled": cooled,
            **({"selection_source": source} if source else {}),
            **({"selection_quota_recovery": True} if selection_quota_recovery else {}),
            **({"selection_event": projected} if selection_only else {}),
            **({"refused_launch": launch, "observation": native.get("journal_observation")} if launch else {}),
            **({"oar_prestart_refusal": True} if oar_input_refused else {}),
            "before_start": True, "journal": journal, "inspection": inspection, "obligation": obligation,
            "idle_thread": idle_thread})
        return result.get("retry_allowed") is True

    return probe


def quota_recovery_probe(
    service: Any, actor: dict[str, Any], *, todo_id: str | None = None, choices: dict[str, str] | None = None,
) -> QuotaRecover:
    """Collect original attempts for delayed recovery. Core owns eligibility and backoff."""
    def probe(slot: str, operation: str, prior: Mapping[str, Any]) -> str | None:
        from ...control_plane.turn_driver.journal_store import turn_journal_path
        from ...paths import validate_goal_id_path_segment
        from .managed_goal_continuation import record_check

        sid = actor["session_id"]
        if has_steward_delivery_output(prior) or not prior.get("turn_id") or not prior.get("completed_at"):
            return None
        # Route possible interruptions to Core without inferring retry permission from silence.
        worker_exit = prior.get("error_code") == "execution_worker_exited"
        restart_probe = prior.get("response") is None and prior.get("delta_count") == 0 and (
            worker_exit or prior.get("status") == "interrupted" or prior.get("error_code") == "server_restarted"
        )
        pre_dispatch = not restart_probe and _is_zero_effect_pre_dispatch_failed_turn(prior)
        native = completed_native_execution(prior)
        quota = bool(native and _is_quota_exhausted_native(native))
        if operation == slot and pre_dispatch:
            return None  # Initial preparation failures use the existing bounded retry.
        if not (pre_dispatch or restart_probe or (native and native.get("ok") is False)):
            return None
        request = service._request(sid, actor["agent_id"], operation, todo_id)
        if choices is not None:
            request["advancement_choices"] = choices
        # Core compares the original request with the receiver and the recorded handoff.
        if actor != request["actor"]:
            return None
        _, root = native_goal_source(service.controller, actor["goal_id"])
        if root is None:
            return None
        source = None
        if (pre_dispatch and operation.endswith(ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX)
                and prior.get("error_code") in ("resume_failed", "model_auth_unavailable")):
            # A subsequent direct reply owns the gap. Never resurrect an older
            # failure or infer a pair from a missing/truncated message tail.
            tail = service.store.previous_reply_turns(sid, errors_only=True, limit=2)
            if next(tail, None) != prior or not (first := next(tail, None)):
                return None
            for failed in (first, prior):
                events = service.store.recovery_events(
                    sid, failed["turn_id"], compaction_revision=failed.get("event_compaction_revision"),
                )
                if not _preparation_failure(failed, events):
                    return None
            source = _retry_observation(first)
        native = native or {}
        key = native.get("resume_turn_key")
        key = key if isinstance(key, str) and key else None
        quota_worker = quota and not choices
        inspection = None
        selector = choices and _selector_event(native) and native["agent_selection"].get("todo_id") is not None
        events = service.store.recovery_events(
            sid, prior["turn_id"], compaction_revision=prior.get("event_compaction_revision"),
        ) if restart_probe or quota_worker or selector else []
        # Discovery cannot repair an incomplete opening or undo worker activity.
        # A clean trace still requires the original journal and Core admission.
        worker_clear = quota_worker and key and _quota_worker_trace(prior, events, native)
        if quota_worker and not worker_clear:
            return None
        selection_trace = (selector and _only_selection_or_preparation(events, native)
                           and events[-1].get("payload") == {"response": prior.get("response")})
        trace = None
        if restart_probe:
            if not (trace := _interruption_trace(prior, events)):
                return None
            # A queued-only exit belongs to the ordinary admission retry.
            if worker_exit and not _preparation_failure(prior, events, native=True):
                return None
            # Stop and launch already rule out precommit retry in Core.
            # Lost replies still require independent settlement readback.
            journal = "unknown"
            if trace["upstream_turn_id"] is None and not trace["interrupt_requested"]:
                try:
                    key, replan = _launch_keys(root, request)
                    if replan is not None:
                        return None
                    journal = "absent" if key is None else "present"
                    if key is not None:
                        inspection = inspect_loopx_turn_journal(
                            root, goal_id=actor["goal_id"], agent_id=actor["agent_id"], turn_key=key,
                        )
                except (OSError, ValueError, RuntimeError):
                    return None
        else:
            # Only a quota worker can retry with an existing journal. A file can
            # rule out absence, but a miss cannot exclude a sibling or replan.
            if key and not quota_worker:
                try:
                    goal = validate_goal_id_path_segment(actor["goal_id"])
                    if turn_journal_path(root, goal_id=goal, turn_key=key).is_file():
                        return None
                except (OSError, ValueError):
                    return None
            attempt = {**request, "turn_instance_id": "managed-session." + slot} if source else request
            journal = _attempt_journal(root, attempt, prior, key)
            if quota_worker:
                if journal != "zero_write":
                    return None
                inspection = inspect_loopx_turn_journal(
                    root, goal_id=actor["goal_id"], agent_id=actor["agent_id"], turn_key=key, retry_failed=True,
                )
            elif journal != "absent":
                return None
        projected = _retry_result(native, quota_worker=quota_worker)
        if quota or native.get("error_code") == "turn_todo_selection_rejected":
            reset = _quota_reset_seconds(native)
            if reset is not None:
                projected["quota_reset_seconds"] = reset
        # Older providers reported exhaustion only in the error text. Keep it
        # distinct from transient failures without forwarding provider prose.
        if choices and quota:
            if projected.get("error_code") not in (None, "quota_exhausted"):
                return None
            projected["error_code"] = "quota_exhausted"
        observed = _retry_observation(prior, None if (pre_dispatch or restart_probe) else projected)
        if trace is not None:
            observed.update(trace)
            prepared = prior.get("native_context_preparation")
            if isinstance(prepared, Mapping) and prepared.get("planned_method") == "thread/resume":
                observed["source_thread_id"] = prepared.get("source_thread_id")
        candidate, due, reason = _delayed_retry(
            service, request, slot, observed, journal, now_ms=time.time_ns() // 1_000_000,
            pre_dispatch_recovery=pre_dispatch,
            inspection=inspection,
            **({"preparation_source": source} if source else {}),
            **({"worker_trace_clear": worker_clear} if quota_worker else {}),
            **({"selection_event": projected} if selection_trace else {}),
        )
        if due is not None:
            record_check(service.controller, sid, "scheduled", next_eligible_at_ms=due, reason=reason)
        return candidate

    return probe


def _delayed_retry(
    service: Any, request: dict[str, Any], slot: str, observed: dict[str, Any], journal: str,
    *, now_ms: int, **facts: Any,
) -> tuple[str | None, int | None, str | None]:
    result = service.admit(request, continuation_retry={
        "quota_recovery": True, "prior": observed, "journal": journal, "now_ms": now_ms, **facts,
    })
    candidate = result.get("retry_operation")
    if (result.get("retry_allowed") is True and isinstance(candidate, str)
            and (candidate.startswith(slot + ADVANCEMENT_QUOTA_RETRY_PREFIX)
                 or candidate == slot + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX)
            and MANAGED_OPERATION_ID_RE.fullmatch(candidate)
            and service.store.turn_for_client(request["actor"]["session_id"], "managed." + candidate) is None):
        return candidate, None, None
    due = result.get("next_eligible_at_ms")
    return None, due if type(due) is int else None, result.get("reason")


def completed_native_execution(turn: Any) -> Mapping[str, Any] | None:
    if not isinstance(turn, Mapping) or turn.get("status") != "completed":
        return None
    response = turn.get("response")
    if not isinstance(response, Mapping):
        return None
    native = response.get("native_loopx")
    return native if isinstance(native, Mapping) else None


def steered_wait(store: object, turn: Mapping[str, Any]) -> bool:
    from .steward_turn_common import delivered_live_steer

    run = completed_native_execution(turn)
    return (turn.get("_automatic_continuation") is True and run is not None
            and run.get("status") == "stopped" and run.get("result_kind") == "wait"
            and run.get("replayed") is False and run.get("quota_slot_spend_count") == 0
            and delivered_live_steer(store, turn.get("session_id") or "", turn.get("turn_id") or ""))


def automatic_advancement(turn: Mapping[str, Any]) -> bool:
    """Only older Turns lack the submission source. Keep ambiguous legacy waits closed."""
    if "_automatic_continuation" in turn:
        return turn["_automatic_continuation"] is not False
    return str(turn.get("client_turn_id") or "").startswith("managed.advancement.")


def retained_choice_owner(
    store: Any, row: Mapping[str, Any], actor: Mapping[str, Any], turn: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Use a verified Session's former workspace for history only, never for execution."""
    from .managed_worktree import observed_worktree

    request = turn.get("loopx_request")
    prior = request.get("actor") if isinstance(request, Mapping) else None
    project, bound = row.get("managed_workspace_path"), row.get("managed_worktree")
    if (not bound or not isinstance(prior, Mapping) or prior == actor
            or row.get("session_id") != actor.get("session_id")
            or prior != {**actor, "workspace_path": prior.get("workspace_path")}):
        return actor
    here, then = actor.get("workspace_path"), prior.get("workspace_path")
    if here == project and then == bound:
        return prior
    if here == bound and isinstance(project, str) and (
        then == project or then == str(Path(bound).with_name(Path(project).name))
    ) and str(observed_worktree(store, row)) == here:
        return prior
    return actor


def progress_after_failed_start(
    store: Any, actor: Mapping[str, Any], todo_id: str, operation: str,
    first: Mapping[str, Any], retry: Mapping[str, Any], following: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    """Only later direct work can advance past two failed preparations. Never replenish retries."""
    if (first.get("error_code") not in _PRE_DISPATCH_ADVANCEMENT_ERROR_CODES
            or not _is_zero_effect_pre_dispatch_failed_turn(first)
            or not _failed_retry(store, actor, todo_id, operation, first, retry)):
        return None
    return direct_progress_in_gap(store, actor, todo_id, retry, following)


def worker_before_unstarted_retry(
    store: Any, controller: Any, actor: dict[str, Any], todo_id: str, operation: str,
    first: Mapping[str, Any], retry: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """Recover the original worker evidence hidden by a retry that never launched."""
    run = completed_native_execution(first)
    if (not run or run.get("result_kind") != "host_failure"
            or not _failed_retry(store, actor, todo_id, operation, first, retry)):
        return None
    events = store.recovery_events(
        actor["session_id"], retry["turn_id"], compaction_revision=retry.get("event_compaction_revision"),
    )
    if not _preparation_failure(retry, events):
        return None
    _, root = native_goal_source(controller, actor["goal_id"])
    if root and _attempt_journal(root, retry["loopx_request"], retry, None) == "absent":
        return run
    return None


def _failed_retry(
    store: Any, actor: Mapping[str, Any], todo_id: str, operation: str,
    first: Mapping[str, Any], retry: Mapping[str, Any],
) -> bool:
    sid = actor.get("session_id")
    if not sid or actor.get("schema_version") != "loopx_managed_session_actor_v0" or not todo_id:
        return False
    # Unlike a single retry, advancing the chain must never depend on legacy error text.
    retry_key = operation + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX
    for turn, key in ((first, operation), (retry, retry_key)):
        if (turn.get("session_id") != sid or turn.get("client_turn_id") != "managed." + key
                or turn.get("_automatic_continuation") is not True
                or has_steward_delivery_output(turn)):
            return False
    if (retry.get("error_code") not in _PRE_DISPATCH_ADVANCEMENT_ERROR_CODES
            or not _is_zero_effect_pre_dispatch_failed_turn(retry)):
        return False
    original = first.get("loopx_request")
    if not isinstance(original, Mapping):
        return False
    row = store.load_session(sid) or {}
    owner = retained_choice_owner(store, row, actor, retry)
    if (original.get("actor") != retained_choice_owner(store, row, actor, first)
            or original.get("todo_id") != todo_id
            or original.get("turn_instance_id") != "managed-session." + operation
            or original.get("work_kind") != "native_turn" or original.get("operation") != "native_turn"
            or not original.get("host") or any(k in original for k in ("advancement_choices", "creation_request", "registered_watch"))
            or retry.get("loopx_request") != {**original, "actor": owner, "turn_instance_id": "managed-session." + retry_key}):
        return False
    end = parse_timestamp(first.get("completed_at"))
    start, stop = parse_timestamp(retry.get("created_at")), parse_timestamp(retry.get("completed_at"))
    return bool(end and start and stop and end < start <= stop)


def direct_progress_in_gap(
    store: Any, actor: Mapping[str, Any], todo_id: str, prior: Mapping[str, Any],
    following: Mapping[str, Any] | None, *, runtime_root: Path | None = None, retained_stop: bool = False,
) -> Mapping[str, Any] | None:
    """Read only the latest reply in this gap. The controller qualifies its settlement and next admission."""
    sid = actor["session_id"]
    row = store.load_session(sid)
    if not row or row.get("continue_goal") is not True:
        return None
    if following is not None:
        before = following.get("turn_id")
        if not isinstance(before, str) or not before:
            return None
    else:
        before = None
        if row.get("active_turn_id") or row.get("last_activity_at") == prior.get("completed_at"):
            return None
    if runtime_root is None:
        direct = store.previous_reply_turn(sid, before_turn_id=before)
    else:
        # A failed choice has no settlement. Only its immediate successor
        # can bridge it; keep the original attempt if the tail is truncated.
        adjacent = store.previous_reply_turns(sid, before_turn_id=before, limit=2)
        direct = next(adjacent, None)
        if next(adjacent, None) != prior:
            return None
    return _qualify_direct_progress(store, row, actor, todo_id, prior, direct, following, runtime_root=runtime_root,
                                   retained_stop=retained_stop)


def _native_request(actor: Mapping[str, Any], turn: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Check the Chat binding shared by direct, scheduled and retained task evidence."""
    request = turn.get("loopx_request")
    if (turn.get("session_id") == actor.get("session_id") and turn.get("origin") == "native_loopx"
            and turn.get("loopx_execution") is True and isinstance(request, Mapping)
            and request.get("actor") == actor and request.get("operation") == request.get("work_kind") == "native_turn"):
        return request
    return None


def _qualify_direct_progress(
    store: Any, row: Mapping[str, Any], actor: Mapping[str, Any], todo_id: str, prior: Mapping[str, Any],
    direct: Mapping[str, Any] | None, following: Mapping[str, Any] | None, *,
    runtime_root: Path | None = None, retained_stop: bool = False, controller: Any = None,
) -> Mapping[str, Any] | None:
    if not direct or automatic_advancement(direct):
        return None
    saved, client = _native_request(actor, direct), direct.get("client_turn_id")
    if (not saved or not saved.get("host") or not isinstance(client, str) or not client.startswith("managed.")
            or saved.get("turn_instance_id") != "managed-session." + client.removeprefix("managed.")
            or any(k in saved for k in ("advancement_choices", "creation_request", "registered_watch"))):
        return None
    original = progress = completed_native_execution(direct)
    if not retained_stop and runtime_root is not None and original and original.get("ok") is False:
        from .managed_progress import recovered_progress
        progress = recovered_progress(store, direct)
    if not progress:
        return None
    if saved.get("todo_id") != todo_id:
        selection = (original or {}).get("agent_selection")
        if (runtime_root is None or saved.get("todo_id") is not None or not isinstance(selection, Mapping)
                or selection.get("host_invoked") is not True or selection.get("todo_id") != todo_id):
            return None
    return _qualify_progress(store, row, actor, todo_id, prior, direct, following, progress, runtime_root,
                             retained_stop, controller)


def _qualify_progress(
    store: Any, row: Mapping[str, Any], actor: Mapping[str, Any], todo_id: str, prior: Mapping[str, Any],
    direct: Mapping[str, Any], following: Mapping[str, Any] | None, progress: Mapping[str, Any],
    runtime_root: Path | None, retained_stop: bool, controller: Any,
) -> Mapping[str, Any] | None:
    """Direct and scheduled progress share the receipt, actor and chronological checks."""
    saved = direct["loopx_request"]
    if runtime_root is not None:
        from .steward_turn_common import committed_steward_result_matches_request
        if not committed_steward_result_matches_request(
            progress, {**saved, "todo_id": todo_id}, runtime_root=runtime_root,
        ):
            return None
    request = prior["loopx_request"]
    if not request.get("host") or request.get("actor") != retained_choice_owner(store, row, actor, prior):
        return None
    handoffs = ()
    if retained_stop and runtime_root is not None and row.get("session_id") == actor["session_id"]:
        handoffs = tuple(_executor_handoffs(row, for_window=True))
    check = None
    if retained_stop:
        execution = completed_native_execution(prior) or {}
        proof = None
        effects = execution.get("effects")
        if direct.get("_automatic_continuation") is True:
            proof = task_stop_observation(controller, row, request["actor"], prior, execution)
            if not proof:
                return None
        elif controller is not None and (execution.get("status") == "failed"
                                       or isinstance(effects, Mapping) and effects.get("state_written") is True):
            proof = _journal_observation(controller, actor, prior, execution)
        check = ScheduledTurnCheck(execution, stop_observation=proof)
    return progress if direct_progress_eligible(
        progress, stop=prior.get("completed_at"), start=direct.get("created_at"), end=direct.get("completed_at"),
        upper=following.get("created_at") if following is not None else row.get("last_activity_at"),
        following=following is not None, source=request["host"], target=saved["host"], transitions=handoffs,
        actor=actor, todo_id=todo_id, prior=check, indexed=controller is not None,
    ) else None


def _owned_execution(
    actor: Mapping[str, Any], turn: Mapping[str, Any], operation: str, choices: Mapping[str, str] | None,
    *, todo_id: str | None = None,
) -> Mapping[str, Any]:
    """Check original Chat ownership before asking the Turn controller about a fresh wake."""
    result = completed_native_execution(turn)
    return result if result and owns_attempt(actor, turn, operation, choices, todo_id=todo_id) else {}


def owns_attempt(
    actor: Mapping[str, Any], turn: Mapping[str, Any], operation: str, choices: Mapping[str, str] | None,
    *, todo_id: str | None,
) -> bool:
    """Check request ownership independently of whether this attempt produced a reply."""
    request, client = _native_request(actor, turn), turn.get("client_turn_id")
    prefix = "managed." + operation
    return (request is not None and turn.get("_automatic_continuation", True) is True
            and request.get("todo_id") == todo_id and request.get("advancement_choices") == choices
            and "registered_watch" not in request and "creation_request" not in request
            and isinstance(client, str) and client.startswith(prefix) and is_advancement_attempt_suffix(client[len(prefix):])
            and request.get("turn_instance_id") == "managed-session." + client.removeprefix("managed.")
            and not has_steward_delivery_output(turn))


def owned_choice_execution(
    store: Any, actor: Mapping[str, Any], turn: Mapping[str, Any], operation: str,
    choices: Mapping[str, str] | None,
) -> Mapping[str, Any]:
    owner = retained_choice_owner(store, store.load_session(actor["session_id"]) or {}, actor, turn)
    return _owned_execution(owner, turn, operation, choices)


def _open_writeback_lock_timeout_unsettled(
    registry: Path | None, root: Path, request: Mapping[str, Any], tid: str, key: str,
) -> bool:
    """Confirm a timed-out durable_writeback journal recorded zero durable effects."""
    from ...cli_commands.turn_settlement_probes import read_original_settlement
    from ...control_plane.effect_program import ReceiptBoundReplayPhase, SettlementIdentity
    from ...control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path

    if registry is None:
        return False
    actor = request["actor"]
    goal, agent = actor["goal_id"], actor["agent_id"]
    try:
        journal = load_turn_journal(turn_journal_path(root, goal_id=goal, turn_key=key))
        if (not journal or journal.get("turn_key") != key or journal.get("status") != "in_progress"
                or journal.get("settlement_result") is not None):
            return False
        plan = journal["plan"]
        bound = SettlementIdentity(goal, agent, tid, request["turn_instance_id"])
        if plan["transaction"]["settlement_plan"]["identity"] != bound.as_dict():
            return False
        readback = read_original_settlement(
            runtime_root=root, registry_path=registry, goal_ref=plan.get("goal_ref"), settlement_identity=bound,
        )
        return (
            readback.identity.value == bound
            and readback.replay_phase == ReceiptBoundReplayPhase.OPEN
            and all(row is None for row in (
                readback.writeback_run, readback.writeback_event, readback.spend_run, readback.spend_event,
                readback.completion_event, readback.supersede_event,
            ))
        )
    except (KeyError, OSError, TypeError, ValueError, RuntimeError):
        return False


def _choice_needs_progress(execution: Mapping[str, Any]) -> bool:
    """Fetch evidence for the controller, which alone decides whether a stop can clear."""
    return "status" not in execution or execution.get("result_kind") in (
        "repair_required", "validation_failed", "host_failure",
    )


def progress_after_failed_choice(
    controller: Any, store: Any, actor: Mapping[str, Any], choices: Mapping[str, str], operation: str,
    turn: Mapping[str, Any], following: Mapping[str, Any] | None, *, index: ManagedHistory | None = None,
) -> Mapping[str, Any] | None:
    """Only a separate settlement can reconcile a selection. Never replay the selector."""
    failed = owned_choice_execution(store, actor, turn, operation, choices)
    selection, effects = failed.get("agent_selection"), failed.get("effects")
    tid = selection.get("todo_id") if isinstance(selection, Mapping) else None
    if not isinstance(tid, str) or tid not in choices:
        return None
    if index is not None and _choice_needs_progress(failed):
        progress = _indexed_progress(store, actor, tid, turn, following, controller, index, revision=choices[tid])
        if progress:
            return progress
    # Only a verified settlement on this exact revision can bridge a
    # retried choice. Keep the legacy gap checks scoped to primary attempts.
    if turn.get("client_turn_id") != "managed." + operation:
        return None
    if index is not None and failed.get("status") == "failed":
        return _progress_after_wait(store, actor, tid, turn, following, controller=controller, index=index)
    key = failed.get("resume_turn_key")
    obs = failed.get("journal_observation")
    absent_journal = obs == {"scope": "original_turn", "status": "unavailable"}
    recovery = obs.get("recovery_decision") if isinstance(obs, Mapping) else None
    recorded = obs.get("recorded_effects") if isinstance(obs, Mapping) else None
    open_lock_timeout = (
        failed.get("error_code") == LOCK_ACQUIRE_TIMEOUT_ERROR_CODE
        and isinstance(obs, Mapping) and obs.get("scope") == "original_turn"
        and obs.get("status") == "observed" and obs.get("journal_consistent") is True
        and obs.get("journal_status") == "in_progress"
        and isinstance(recovery, Mapping) and recovery.get("resume_from") == "durable_writeback"
        and isinstance(recorded, Mapping) and recorded.get("quota_spent") is False
        and recorded.get("scheduler_acknowledged") is False
    )
    if (turn.get("_automatic_continuation") is not True or not turn.get("turn_id")
            or failed.get("ok") is not False or failed.get("schema_version") != "loopx_turn_execution_v0"
            or failed.get("mode") != "run_once" or failed.get("effects_scope") != "current_invocation"
            or not (absent_journal or open_lock_timeout)
            or any(k in failed for k in ("receipt", "result_kind", "settlement_result", "status"))
            or not isinstance(selection, Mapping) or selection.get("host_invoked") is not True
            or not isinstance(effects, Mapping) or effects.get("host_invoked") is not True
            or (effects.get("state_written", False) is not None and effects.get("state_written") is not True)
            or effects.get("quota_spent", False) is not None or effects.get("scheduler_acknowledged", False) is not None
            or (absent_journal and turn.get("upstream_turn_id")) or turn.get("delta_count") != 0
            or not isinstance(key, str)):
        return None
    registry, root = native_goal_source(controller, actor["goal_id"])
    if root is None:
        return None
    # Do the inexpensive temporal and direct receipt checks before an
    # instance lookup. Missing evidence alone never lets this work proceed.
    progress = direct_progress_in_gap(store, actor, tid, turn, following, runtime_root=root)
    if not progress or progress.get("resume_turn_key") == key:
        return None
    request = turn["loopx_request"]
    if open_lock_timeout:
        return progress if _open_writeback_lock_timeout_unsettled(registry, root, request, tid, key) else None
    if not _settled_selection_events(store, turn, failed, following=following,
                                     actor=actor, choices=choices, root=root):
        return None
    return progress if _attempt_journal(root, request, turn, key) == "absent" else None


def _attempt_journal(root: Path, request: Mapping[str, Any], turn: Mapping[str, Any], key: str | None) -> str:
    return _inspect_turn_native_journals(
        root, actor=request["actor"], turn=turn, attempt_turn_instance_id=request["turn_instance_id"],
        primary_resume_keys=[key] if key else [], replan_resume_keys=[], exact_attempt=True,
    )


def needs_settlement_journal(execution: Mapping[str, Any]) -> bool:
    """Fetch candidate writebacks only. Core validates the closeout and any fresh window."""
    kind = execution.get("result_kind")
    return kind == "repair_required" or (
        kind in ("replan_required", "validated_progress")
        and execution.get("quota_slot_spend_count") == 0
    )


def task_stop_observation(
    controller: Any, session: Mapping[str, Any], actor: Mapping[str, Any],
    turn: Mapping[str, Any], execution: Mapping[str, Any],
    *, latest: bool = False, following: Mapping[str, Any] | None = None,
    review: tuple[ManagedHistory | None, Mapping[str, Any], str] | None = None,
) -> dict[str, Any] | None:
    request = turn["loopx_request"]
    needs_window = (_choice_needs_progress(execution)
                    or execution.get("result_kind") in ("wait", "user_action_required")
                    or needs_settlement_journal(execution))
    if controller is None or not needs_window or not request.get("host"):
        return stopped_turn_observation(controller, actor, turn, execution)
    proof = _journal_observation(controller, actor, turn, execution)
    if proof:
        from ...managed_runtime.scheduler import DEFAULT_MANAGED_POLL_INTERVAL_SECONDS as _DEFAULT_POLL_INTERVAL_SECONDS

        if review and execution.get("result_kind") == "host_failure":
            from .managed_route import reviewed_after_wait

            # The original workspace proves attempt ownership. The current actor
            # owns the review after the last attempt, even an unstarted retry.
            index, last, tid = review
            if reviewed_after_wait(controller.store, controller, dict(actor), index, last, tid, following=following):
                proof["reviewed_todo"] = tid
        # Historical windows never need another scan of the ingress ledger.
        if latest and execution.get("result_kind") == "wait" and steered_wait(controller.store, turn):
            proof["delivered_live_steer"] = True
        if latest and proof.get("incomplete_result") == "no_typed_host_result" and session.get("agent_id") == "agy-cli":
            from .managed_progress import managed_thread_rotation

            proof["stalled_thread"] = managed_thread_rotation(
                controller, session, "agy-cli", session.get("upstream_thread_id"), stalled_turn=turn,
            )
        if needs_settlement_journal(execution) and execution.get("replayed") is True:
            proof.update(_interrupted_facts(completed_native_execution(turn)))
        proof.update(_executor_window(session, turn, following), observed_at_ms=time.time_ns() // 1_000_000,
                     poll_interval_ms=int(_DEFAULT_POLL_INTERVAL_SECONDS * 1000),
                     automatic=turn.get("_automatic_continuation"), bound_todo=request.get("todo_id"))
    return proof


def stopped_turn_observation(
    controller: Any, actor: Mapping[str, Any], turn: Mapping[str, Any], execution: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Read task effects only for an owned stop with aggregate invocation writes."""
    effects = execution.get("effects")
    if (controller is None or execution.get("status") != "stopped" or not execution.get("agent_selection")
            or not isinstance(effects, Mapping) or effects.get("state_written") is not True):
        return None
    return _journal_observation(controller, actor, turn, execution)


def _journal_observation(
    controller: Any, actor: Mapping[str, Any], turn: Mapping[str, Any], execution: Mapping[str, Any],
    *, review: bool = False, watch: bool = False,
) -> dict[str, Any] | None:
    """Project the attempted Turn, never the active session's latest unrelated result."""
    from ...control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path
    from ...control_plane.turn_driver.turn_journal_runtime import interpret_turn_journal_projection
    from ...paths import validate_goal_id_path_segment

    key = execution.get("resume_turn_key")
    allow_settlement = review or needs_settlement_journal(execution)
    if not isinstance(key, str) or (not allow_settlement and execution.get("settlement_result") is not None):
        return None
    try:
        goal = validate_goal_id_path_segment(actor["goal_id"])
        registry, root = native_goal_source(controller, goal)
        journal = load_turn_journal(turn_journal_path(root, goal_id=goal, turn_key=key))
        if not journal or journal.get("settlement_result") != execution.get("settlement_result"):
            return None
        proof = interpret_turn_journal_projection(
            journal, goal_id=goal, agent_id=actor["agent_id"], turn_key=key, retry_failed=review,
        )
        plan = journal["plan"]
        receipt = journal.get("receipt") if "status" not in execution else journal["receipt"]
        facts = {"turn_key": key, "receipt": receipt,
                 "identity": plan["transaction"]["settlement_plan"]["identity"],
                 "request_instance": turn["loopx_request"]["turn_instance_id"],
                 "inspection": {k: proof[k] for k in (
                     "schema_version", "journal_consistent", "replay_legal", "journal_status",
                     "turn_key_matches", "goal_matches", "owner_matches", "recorded_effects",
                 )}}
        if execution.get("result_kind") == "wait" and isinstance(receipt, Mapping):
            from ...control_plane.turn_driver.host_candidate import stopped_result_reason

            if (reason := stopped_result_reason(journal, receipt)) not in (None, "wait"):
                facts["incomplete_result"] = reason
        if "status" not in execution:
            facts["inspection"].update(recovery_decision=proof["recovery_decision"], completed_phases=journal["completed_phases"])
        if isinstance(journal.get("host"), Mapping):
            facts["journal_host"] = journal["host"].get("kind")
        bound_gap = "status" not in execution and bool(turn["loopx_request"].get("todo_id"))
        if bound_gap:
            selected = plan["route"]["selected_todo"]
            if not isinstance(selected, Mapping):
                return None
            facts.update(planned_todo=selected.get("todo_id"), has_usage=journal.get("host_attempt_usage", {}) != {},
                         settlement_matches="settlement_result" in journal)
        if execution.get("result_kind") == "host_failure":
            ref = plan.get("goal_ref")
            if isinstance(ref, Mapping):
                facts["goal_instance_id"] = ref.get("goal_instance_id")
        if watch or review or bound_gap or execution.get("result_kind") in ("host_failure", "validation_failed"):
            facts.update(
                host=journal["host"],
                attempt=journal["host_attempt_count"],
                completed_phases=journal["completed_phases"],
                has_result="host_result" in journal, has_attempted_effect="effect_attempts" in journal,
            )
            for field in ("host_failure", "validation_stage", "task_validation", "admission"):
                if field in journal:
                    facts[field] = journal[field]
        if watch or "admission" in facts:
            facts["cadence"] = plan.get("work_contract", {}).get("automation_cadence_readback")
        if watch:
            selected = plan["route"]["selected_todo"]
            facts["selected"] = {k: selected[k] for k in ("todo_id", "claimed_by", "task_class", "next_due_at", "status")}
        if review:
            from ...control_plane.quota.live_decision_turn_reads import review_delegations
            from ...control_plane.turn_driver.replan_successor import admitted_replan_obligation_and_packet

            obligation, packet = admitted_replan_obligation_and_packet(plan)
            facts.update(
                pending_delegation=review_delegations(plan["work_contract"], actor["agent_id"]),
                automatic=turn.get("_automatic_continuation"), route=plan["route"],
                source=turn["loopx_request"].get("host"),
                recovery=proof["recovery_decision"], settlement_matches=journal.get("settlement_result") is not None,
                obligation=obligation["obligation_id"], context=obligation["replan_context"]["context_id"],
                delivered=packet["stride_control"]["reference_context_id"],
                delivered_obligation=packet["stride_control"]["reference_obligation_id"],
            )
            if "host_result" in journal:
                stride = journal["host_result"]["agent_vision"]["stride_decision"]
                facts.update(
                    validation=journal["task_validation"], host_kind=journal["host_result"]["result_kind"],
                    cited=stride["reference_context_id"], cited_obligation=stride["reference_obligation_id"],
                )
            if "status" not in execution and proof["recovery_decision"].get("resume_from") == "durable_writeback":
                from ...cli_commands.turn_settlement_probes import read_original_settlement
                from ...control_plane.effect_program import SettlementIdentity
                from .managed_progress import writeback_facts

                bound = SettlementIdentity(goal, actor["agent_id"], None, facts["request_instance"],
                                           replan_obligation_id=facts["obligation"])
                if (bound.as_dict() != facts["identity"]
                        or (plan.get("goal_ref") or {}).get("goal_instance_id") != actor.get("goal_instance_id")):
                    return None
                readback = read_original_settlement(runtime_root=root, registry_path=registry,
                                                    goal_ref=plan.get("goal_ref"), settlement_identity=bound)
                facts.update(writeback_facts(readback, bound, journal.get("effect_attempts") or {}))
                facts["journal_result_kind"] = journal["result_kind"]
                facts["inspection"]["last_recovery"] = proof["last_recovery"]
        return facts
    except (KeyError, OSError, ValueError, TypeError, RuntimeError):
        # Never infer zero task effects from an unavailable or ambiguous journal.
        return None


def scheduled_followup(
    actor: Mapping[str, Any], guard: Mapping[str, Any], turn: Mapping[str, Any],
    *, operation: str, choices: Mapping[str, str] | None = None,
    obligation: str | None = None, wait_count: int = 0, exhausted: bool = False,
    stop_observation: Mapping[str, Any] | None = None, recovery: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    result = _owned_execution(actor, turn, operation, choices)
    if not result:
        return {}
    checks = scheduled_turn_followups(
        guard, [ScheduledTurnCheck(result, exhausted, stop_observation, recovery)],
        actor=actor, obligation=obligation, wait_count=wait_count,
    )
    return checks[0] if checks else {}


def replan_operation(obligation: str) -> str:
    return "replan." + hashlib.sha256(obligation.encode()).hexdigest()[:40]


def _review_retry(
    service: Any, actor: dict[str, Any], slot: str, prior: Mapping[str, Any], obligation: str,
    now_ms: int, observe: Callable[[str], None], retries: set[str], *, source: Mapping[str, Any] | None,
) -> tuple[str | None, int | None, Mapping[str, Any]]:
    """Follow contiguous preparation attempts without counting them as reviews."""
    sid = actor["session_id"]
    operation = slot + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX if source is not None else slot
    request = service._request(sid, actor["agent_id"], operation)
    if actor != request["actor"]:
        return None, None, prior
    seen = {operation} if source is not None else set()
    for token in numbered_retry_operations(slot):
        if (not prior.get("turn_id") or prior.get("session_id") != sid
                or prior.get("client_turn_id") != "managed." + operation
                or prior.get("loopx_request") != request or prior.get("_automatic_continuation") is not True
                or has_steward_delivery_output(prior)):
            break
        # A numbered attempt can reach Core and still be refused before dispatch.
        native = completed_native_execution(prior)
        if native is None:
            if not _is_zero_effect_pre_dispatch_failed_turn(prior):
                break
        elif (native.get("ok") is not False or prior.get("upstream_turn_id") is not None
              or prior.get("execution_dispatch") is not None or prior.get("native_context_preparation") is not None
              or not _zero_write_hook_rows(native) or classify_native_payload_effects(native) != "zero_write"):
            break
        existing = service.store.turn_for_client(sid, "managed." + token, observe_client=observe)
        if existing is None:
            # A lookup miss inspected the entire session. Only the contiguous
            # prefix just read is expected. Other suffixes imply a gap or fork.
            retries.difference_update(seen)
            if retries or next(service.store.previous_reply_turns(sid, errors_only=native is None, limit=1), None) != prior:
                break
            events = service.store.recovery_events(
                sid, prior["turn_id"], compaction_revision=prior.get("event_compaction_revision"),
            )
            if native is None:
                if not _preparation_failure(prior, events):
                    break
            elif (not _only_selection_or_preparation(events, native)
                  or events[-1].get("payload") != {"response": prior.get("response")}):
                break
            _, root = native_goal_source(service.controller, actor["goal_id"])
            if root is None:
                break
            key = native.get("resume_turn_key") if native else None
            journal = _attempt_journal(root, {**request, "turn_instance_id": "managed-session." + slot}, prior, key)
            parent = None
            if source is not None:
                parent = _retry_observation(source, _retry_result(completed_native_execution(source) or {}))
            observed = _retry_observation(prior, _retry_result(native) if native else None)
            candidate, due, _ = _delayed_retry(
                service, request, slot, observed, journal,
                now_ms=now_ms, obligation=obligation, pre_dispatch_recovery=True, preparation_source=parent,
            )
            return candidate, due, prior
        seen.add(token)
        operation, prior, source = token, existing, None
        request = {**request, "turn_instance_id": "managed-session." + token}
    return None, None, prior


def next_replan_attempt(
    service: Any, actor: dict[str, Any], guard: Mapping[str, Any], obligation: str, *, now_ms: int,
    review: dict[str, str] | None = None,
) -> tuple[str | None, int | None]:
    """Recheck each wait, rejection or interrupted review under one current Quota snapshot."""
    base = replan_operation(obligation)
    recover = recovery_probe(service, actor, obligation=obligation, review=review)
    attempt = 0
    review_history: dict[str, int] = {}
    while True:
        # Bound transport size independently of the number of prior waits.
        waits: list[ScheduledTurnCheck] = []
        ends: list[float] = []
        candidate = None
        for _ in range(16):
            operation = f"{base}.review.{attempt}" if attempt else base
            # A miss already visits every Chat header. Retain only evidence
            # of a later slot or retry, never a grant to skip an attempt.
            later = False
            retries: set[str] = set()
            ordinal = str(attempt)

            def observe(client: str) -> None:
                nonlocal later
                position = _attempt_position(client, base, ".review.")
                if position is None or not MANAGED_OPERATION_ID_RE.fullmatch(client.removeprefix("managed.")):
                    return
                digits, suffix = position
                if (len(digits), digits) > (len(ordinal), ordinal):
                    later = True
                elif digits == ordinal and suffix:
                    retries.add(operation + suffix)

            prior = service.store.turn_for_client(actor["session_id"], "managed." + operation, observe_client=observe)
            if prior is None:
                if later or retries:
                    return None, None
                candidate = operation
                break
            candidate, previous = retry_candidate(
                service.store, actor, operation, prior, recover, observe_client=observe,
            )
            if (previous.get("status") == "failed" and not candidate and review is None
                    and (guard.get("replan_action_packet") or {}).get("obligation_id") == obligation):
                source = prior if previous is not prior else None
                if source is not None and (previous.get("error_code") != "resume_failed" or not recover(operation, source)):
                    return None, None
                candidate, due, previous = _review_retry(
                    service, actor, operation, previous, obligation, now_ms, observe, retries, source=source,
                )
                if due is not None and not later:
                    return None, due
            if candidate:
                if later or any(not candidate.startswith(key + ".") for key in retries):
                    return None, None
                break
            completed = parse_timestamp(previous.get("completed_at"))
            execution = _owned_execution(actor, previous, operation, None)
            if not completed or not execution:
                return None, None
            observation = None
            stop_observation = None
            interrupted = "status" not in execution and "journal_observation" in execution
            if _review_needs_journal(execution) or interrupted:
                observation = _journal_observation(service.controller, actor, previous, execution, review=True)
                if interrupted and observation and observation["source"] == "oar" and previous.get("turn_id"):
                    events = service.store.recovery_events(
                        actor["session_id"], previous["turn_id"],
                        compaction_revision=previous.get("event_compaction_revision"),
                    )
                    if (_oar_launch_events(previous, events, execution)
                            and events[-1].get("payload") == {"response": previous.get("response")}):
                        policy = events[-4]["payload"].get("sandbox_policy")
                        if isinstance(policy, Mapping):
                            observation["admitted_scope"] = policy.get("admittedWriteScope")
            elif (
                execution.get("status") == "stopped"
                and isinstance(execution.get("effects"), Mapping)
                and execution["effects"].get("state_written") is True
            ):
                stop_observation = _journal_observation(service.controller, actor, previous, execution)
            waits.append(
                ScheduledTurnCheck(
                    execution,
                    stop_observation=stop_observation,
                    review_observation=observation,
                )
            )
            ends.append(completed.timestamp())
            attempt += 1
        checks = scheduled_turn_followups(
            guard, waits, actor=actor, obligation=obligation, wait_count=attempt - len(waits) + 1,
            review_history=review_history,
        )
        if len(checks) != len(waits):
            return None, None
        for end, check in zip(ends, checks, strict=True):
            delay = check.get("recheck_after_seconds")
            if type(delay) is not int or delay < 0:
                return None, None
            due = int((end + delay) * 1000)
            if due > now_ms:
                return None, due
        if candidate:
            return candidate, None


def choice_operation(revisions: Mapping[str, str]) -> str:
    return "advancement.choice." + hashlib.sha256("|".join(sorted(revisions.values())).encode()).hexdigest()[:40]


def recent_automatic_turns(
    store: Any, session: Mapping[str, Any], actor: Mapping[str, Any], *, before_turn_id: str | None = None,
) -> list[dict[str, Any]]:
    """Limit interrupted writeback recovery to adjacent automatic work."""
    if not session.get("last_activity_at") or not session.get("continue_goal"):
        return []
    history = []
    for turn in store.previous_reply_turns(actor["session_id"], before_turn_id=before_turn_id or None, limit=64):
        if (not automatic_advancement(turn) or not isinstance(turn.get("loopx_request"), Mapping)
                or not completed_native_execution(turn)):
            break
        history.append(turn)
    return history


def _progress_after_wait(
    store: Any, actor: Mapping[str, Any], todo_id: str, waited: Mapping[str, Any],
    following: Mapping[str, Any] | None, *, controller: Any = None, index: ManagedHistory | None = None,
) -> Mapping[str, Any] | None:
    """Qualify the same release for a retained wait and a consumed budget slot."""
    request = _native_request(actor, waited)
    if (not request or not request.get("host") or request.get("todo_id") not in (None, todo_id)
            or not actor.get("session_id") or actor.get("schema_version") != "loopx_managed_session_actor_v0"
            or has_steward_delivery_output(waited)):
        return None
    if index is None or controller is None:
        return direct_progress_in_gap(store, actor, todo_id, waited, following, retained_stop=True)
    return _indexed_progress(store, actor, todo_id, waited, following, controller, index)


def _indexed_progress(
    store: Any, actor: Mapping[str, Any], todo_id: str, waited: Mapping[str, Any],
    following: Mapping[str, Any] | None, controller: Any, index: ManagedHistory, *, revision: str | None = None,
) -> Mapping[str, Any] | None:
    """Keep manual gap evidence separate from a resumed automatic task of the exact revision."""
    automatic = revision is not None
    key = (index.bound_before(todo_id, revision, following) if automatic
           else index.explicit_before(todo_id, following))
    if not key:
        return None
    sid = actor["session_id"]
    direct = store.load_turn(sid, key)
    session = store.load_session(sid)
    if (not direct or direct.get("turn_id") != key or direct.get("_automatic_continuation") is not automatic
            or not session or session.get("continue_goal") is not True):
        return None
    _, root = native_goal_source(controller, actor["goal_id"])
    if revision is not None:
        operation = advancement_operation(direct.get("client_turn_id"), revision)
        if not operation or not root:
            return None
        progress = _owned_execution(actor, direct, operation, None, todo_id=todo_id)
        if not progress or not direct["loopx_request"].get("host"):
            return None
        return _qualify_progress(store, session, actor, todo_id, waited, direct, following, progress, root, True, controller)
    return _qualify_direct_progress(
        store, session, actor, todo_id, waited, direct, following, runtime_root=root, retained_stop=True, controller=controller,
    )


def _attempt_position(client: object, base: str, marker: str) -> tuple[str, str] | None:
    """Parse canonical Chat slots without converting persisted ordinals to loop bounds."""
    if not isinstance(client, str) or not client.startswith("managed." + base):
        return None
    suffix = client[len("managed." + base):]
    if is_advancement_attempt_suffix(suffix):
        return "0", suffix
    if suffix.startswith(marker):
        step, dot, retry = suffix[len(marker):].partition(".")
        if (step.isascii() and step.isdecimal() and not step.startswith("0")
                and is_advancement_attempt_suffix(dot + retry)):
            return step, dot + retry
    return None


def advancement_operation(client: object, base: str) -> str | None:
    """Parse only canonical persisted progress and retry identities for this revision."""
    position = _attempt_position(client, base, ADVANCEMENT_PROGRESS_STEP_PREFIX)
    if position is None:
        return None
    step, _ = position
    return base if step == "0" else base + ADVANCEMENT_PROGRESS_STEP_PREFIX + step


def _executor_window(
    session: Mapping[str, Any], turn: Mapping[str, Any], following: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """A closed gap ends at its actual successor, independent of later handoffs."""
    from .steward_managed_mode import managed_session_host_for_session

    if following is None:
        target, start = managed_session_host_for_session(session), session.get("last_activity_at")
    else:
        request = following.get("loopx_request")
        target = request.get("host") if isinstance(request, Mapping) else None
        start = following.get("created_at")
    return executor_window(turn["loopx_request"].get("host"), target, tuple(_executor_handoffs(session, for_window=True)),
                           turn.get("completed_at"), start)


def _selection_observation(
    controller: Any, session: Mapping[str, Any], turn: Mapping[str, Any], execution: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """Transport evidence for the old selector only. Never turn a gap into a successful Turn."""
    key, request = execution.get("resume_turn_key"), turn["loopx_request"]
    if (turn.get("_automatic_continuation") is not True or not isinstance(key, str) or not key
            or not request.get("host")):
        return None
    if execution.get("journal_observation") != {"scope": "original_turn", "status": "unavailable"}:
        return task_stop_observation(controller, session, request["actor"], turn, execution)
    if turn.get("upstream_turn_id") or turn.get("delta_count") != 0:
        return None
    window = _executor_window(session, turn)
    # Only cross-executor selection gaps consume an absence proof. Let Core
    # observe the window without claiming absence or reading unrelated history.
    if window["source"] == window["target"]:
        return window
    _, root = native_goal_source(controller, request["actor"]["goal_id"])
    if root is None or not _settled_selection_events(
        controller.store, turn, execution, following=None, actor=request["actor"],
        choices=request["advancement_choices"], root=root,
    ):
        return None
    return dict(selection_only=True, journal=_attempt_journal(root, request, turn, key), **window)


def superseded_stop(
    execution: Mapping[str, Any], owner_wake: bool, index: ManagedHistory | None, stopped: Any,
) -> bool:
    """New input may reopen an ordinary stop, never an unresolved local effect or provider limit."""
    hook = execution.get("turn_start_capability_hook_dispatch")
    if (execution.get("status") != "stopped" or execution.get("result_kind") not in ("wait", "user_action_required")
            or (isinstance(hook, Mapping) and hook.get("uncertain_local_effects") is True)
            or _is_quota_exhausted_native(execution)):
        return False
    newer = getattr(index, "latest_stop_superseder", None)
    return owner_wake or (newer is not None and (end := parse_timestamp(stopped)) is not None and end < newer)


def selected_choice_attempt(
    turn: Mapping[str, Any], execution: Mapping[str, Any], revisions: Mapping[str, str],
) -> tuple[str, str, dict[str, str]] | None:
    """Locate a selected revision. Admission still verifies ownership and receipts."""
    choices = turn["loopx_request"].get("advancement_choices")
    selection = execution.get("agent_selection")
    if not isinstance(choices, dict) or not isinstance(selection, Mapping):
        return None
    tid = selection.get("todo_id")
    if (not isinstance(tid, str) or tid not in revisions or choices.get(tid) != revisions[tid]
            or not all(isinstance(item, str) for item in choices.values())):
        return None
    operation = advancement_operation(turn.get("client_turn_id"), choice_operation(choices))
    return (tid, operation, choices) if operation else None


def held_choice_ids(
    store: Any, session: Mapping[str, Any], actor: Mapping[str, Any], guard: Mapping[str, Any],
    revisions: Mapping[str, str], *, controller: Any = None, index: ManagedHistory | None = None,
    renewed: set[str] | None = None, owner_wake: bool = False,
    user_action_held: set[str] | None = None,
) -> set[str]:
    """Only a selected task revision can retain a stop. Chat ordering is irrelevant."""
    from .managed_history import managed_history

    index = index or managed_history(store, actor["session_id"], revisions)
    stopped: list[ScheduledTurnCheck] = []
    user_action_tids: set[str] = set()
    for turn in index.earlier_choices(store, actor["session_id"], revisions):
        request, execution = turn.get("loopx_request"), completed_native_execution(turn)
        if not isinstance(request, Mapping) or not execution:
            continue
        selected = selected_choice_attempt(turn, execution, revisions)
        if not selected:
            continue
        tid, operation, choices = selected
        owner = retained_choice_owner(store, session, actor, turn)
        if not _owned_execution(owner, turn, operation, choices):
            continue
        if superseded_stop(execution, owner_wake, index, turn.get("completed_at")):
            continue
        if (controller is not None and _choice_needs_progress(execution)
                and _indexed_progress(store, actor, tid, turn, None, controller, index, revision=choices[tid])):
            continue
        if (controller is not None
                and execution.get("status") in ("stopped", "failed")
                and _progress_after_wait(store, actor, tid, turn, None, controller=controller, index=index)):
            continue
        if execution.get("status") in ("stopped", "failed") or execution.get("result_kind") == "repair_required":
            proof = task_stop_observation(controller, session, actor, turn, execution, latest=True, review=(index, turn, tid))
            if proof and execution.get("status") == "failed" and (reset := _quota_reset_seconds(execution)):
                execution = {**execution, "quota_reset_seconds": reset}
            if execution.get("status") == "stopped" and execution.get("result_kind") == "user_action_required":
                user_action_tids.add(tid)
            stopped.append(ScheduledTurnCheck(execution, stop_observation=proof))
        elif controller is not None and "status" not in execution:
            proof = _selection_observation(controller, session, turn, execution)
            if proof:
                stopped.append(ScheduledTurnCheck(execution, stop_observation=proof))
    outcomes = scheduled_turn_followups(guard, stopped, actor=actor)
    if renewed is not None:
        renewed.update(item["resume_todo_id"] for item in outcomes if "resume_todo_id" in item)
    excluded = {item["exclude_todo_id"] for item in outcomes if "exclude_todo_id" in item}
    if user_action_held is not None:
        user_action_held.update(excluded & user_action_tids)
    return excluded

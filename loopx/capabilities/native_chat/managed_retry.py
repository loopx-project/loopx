"""Gather local Chat and original Turn evidence for one managed pre-commit retry."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ...control_plane.runtime.time import parse_timestamp, timestamp_age_at_least
from ...control_plane.turn_driver.recovery import inspect_loopx_turn_journal
from ...file_lock import LOCK_ACQUIRE_TIMEOUT_ERROR_CODE
from ...hosts.codex_rollout_file import codex_thread_idle_during
from .steward_commands import native_goal_source
from .steward_followup_reconcile import (
    _inspect_turn_native_journals,
    has_steward_delivery_output,
)
from .steward_monitor_turns import (
    ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
    ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS,
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
)

Recover = Callable[[str, Mapping[str, Any]], bool]


def retry_candidate(
    store: Any, actor: Mapping[str, Any], operation: str, prior: Mapping[str, Any],
    recover: Recover | None,
) -> tuple[str | None, Mapping[str, Any]]:
    """Use the same stable suffix across polls and restarts, including after a successful retry."""
    native = (prior.get("response") or {}).get("native_loopx") or {}
    preparing = prior.get("status") == "failed" and prior.get("error_code") == "model_auth_unavailable"
    if not preparing and (prior.get("status") != "completed" or native.get("ok") is not False
            or not (native.get("error_code") == LOCK_ACQUIRE_TIMEOUT_ERROR_CODE
                    or native.get("result_kind") == "host_failure")):
        return None, prior
    if operation.endswith((ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX, ADVANCEMENT_ADMISSION_RETRY_SUFFIX)):
        return None, prior
    # Preparing the adapter can fail before the worker starts. Keep this
    # separate from the single native attempt, including across a restart.
    suffixes = [ADVANCEMENT_ADMISSION_RETRY_SUFFIX]
    if not preparing:
        suffixes.insert(0, ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX)
    attempts = [(operation, prior)]
    for suffix in suffixes:
        operation, previous = attempts[-1]
        retry = operation + suffix
        existing = store.turn_for_client(actor["session_id"], "managed." + retry)
        if existing is None:
            if recover and len(retry) <= 100 and all(recover(key, turn) for key, turn in attempts):
                return retry, previous
            return None, previous
        expected = {**prior["loopx_request"], "turn_instance_id": "managed-session." + retry}
        if (existing.get("session_id") != actor["session_id"] or existing.get("origin") != "native_loopx"
                or existing.get("client_turn_id") != "managed." + retry or existing.get("loopx_request") != expected):
            raise ValueError("the prior managed retry has a different original request")
        if (suffix == ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX and existing.get("status") == "failed"
                and existing.get("error_code") == "model_auth_unavailable"):
            attempts.append((retry, existing))
            continue
        if existing.get("status") in {"failed", "interrupted"} or (
                existing.get("status") == "completed"
                and ((existing.get("response") or {}).get("native_loopx") or {}).get("ok") is not True):
            raise ValueError("the managed attempt exhausted its single pre-commit retry")
        return None, existing
    return None, prior


def recovery_probe(
    service: Any, actor: dict[str, Any], *, todo_id: str | None = None,
    watch: dict[str, Any] | None = None, choices: dict[str, str] | None = None,
    obligation: str | None = None,
) -> Recover:
    """The adapter observes the existing records. Managed admission decides whether to proceed."""
    def probe(operation: str, prior: Mapping[str, Any]) -> bool:
        from .managed_goal_continuation import record_check

        sid = actor["session_id"]
        record_check(service.controller, sid, "admission_failed")
        if (not timestamp_age_at_least(prior.get("completed_at"), ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS, now=None)
                or has_steward_delivery_output(prior) or not prior.get("turn_id")):
            return False
        request = service._request(sid, actor["agent_id"], operation, todo_id)
        if watch is not None:
            request["registered_watch"] = watch
        if choices is not None:
            request["advancement_choices"] = choices
        if actor != request["actor"] or prior.get("loopx_request") != request:
            return False
        events = service.store.events_after(sid, prior["turn_id"], None)
        kinds = [e.get("kind") for e in events]
        preparing = prior.get("status") == "failed"
        native = (prior.get("response") or {}).get("native_loopx") or {}
        # A missing/extra event or any upstream start leaves the original attempt in place.
        if preparing:
            if (prior.get("response") is not None or kinds != ["turn.queued", "turn.failed"]
                    or events[-1]["payload"].get("error_code") != prior.get("error_code")):
                return False
        elif (kinds != ["turn.queued", "agent.phase", "manager.context", "native_loopx.result", "turn.completed"]
                or events[1]["payload"].get("phase") != "manager_context" or events[-2]["payload"] != native):
            return False
        _, root = native_goal_source(service.controller, actor["goal_id"])
        if root is None:
            return False
        key = native.get("resume_turn_key")
        journal = _inspect_turn_native_journals(root, actor=actor, turn=prior,
            attempt_turn_instance_id=request["turn_instance_id"], primary_resume_keys=[key] if key else [],
            replan_resume_keys=[], exact_attempt=True)
        inspection = None
        idle_thread = None
        if obligation and journal == "zero_write" and key:
            inspection = inspect_loopx_turn_journal(root, goal_id=actor["goal_id"],
                agent_id=actor["agent_id"], turn_key=key, retry_failed=True)
            session = service.store.load_session(sid) or {}
            thread, home = session.get("upstream_thread_id"), session.get("codex_home")
            start, end = parse_timestamp(prior.get("created_at")), parse_timestamp(prior.get("completed_at"))
            if (thread and home and start and end and codex_thread_idle_during(
                    Path(home), thread_id=thread, started_at=start, completed_at=end)):
                idle_thread = thread
        # Omit raw prompts, hook dispatches, message bodies and provider diagnostics.
        observed = {key: prior.get(key) for key in (
            "session_id", "client_turn_id", "origin", "loopx_execution", "status", "loopx_request",
            "delta_count", "upstream_turn_id", "started_at", "first_event_at", "error_code",
        )}
        observed["has_error"] = prior.get("error") is not None
        observed["response"] = None if preparing else {"native_loopx": {k: native[k] for k in (
            "ok", "schema_version", "mode", "status", "result_kind", "replayed", "effects", "effects_scope",
            "error_code", "agent_selection", "receipt", "resume_turn_key", "quota_slot_spend_count",
        ) if k in native}}
        result = service.admit(request, continuation_retry={"prior": observed, "cooled": True,
            "before_start": True, "journal": journal, "inspection": inspection, "obligation": obligation,
            "idle_thread": idle_thread})
        return result.get("retry_allowed") is True

    return probe

"""Native Turn effect reconciliation for Steward follow-up re-arm decisions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ...control_plane.turn_driver.transaction import LOOPX_TURN_EXECUTION_SCHEMA_VERSION

if TYPE_CHECKING:
    from .steward_monitor_turns import StewardControllerProtocol

TURN_DELIVERY_EFFECT_FIELDS = ("state_written", "quota_spent", "scheduler_acknowledged")


def has_no_turn_delivery_effects(effects: Mapping[str, object]) -> bool:
    return all(effects.get(key) is False for key in TURN_DELIVERY_EFFECT_FIELDS)


def has_steward_delivery_output(turn: Mapping[str, object]) -> bool:
    resp = turn.get("response")
    return isinstance(resp, Mapping) and bool(
        resp.get("steward_owner_report_queued")
        or resp.get("context_handoff")
        or resp.get("steward_user_action_receipts")
    )


def classify_native_payload_effects(payload: object) -> str:
    """Classify a persisted native_loopx payload as committed, zero_write, or unknown."""
    if not isinstance(payload, Mapping):
        return "unknown"
    effects = payload.get("effects")
    receipt = payload.get("receipt")
    settlement = payload.get("settlement_result")
    scheduler = payload.get("scheduler")
    if (
        payload.get("status") == "committed"
        or (isinstance(effects, Mapping) and any(effects.get(key) is True for key in TURN_DELIVERY_EFFECT_FIELDS))
        or (isinstance(receipt, Mapping) and receipt.get("status") == "committed")
        or (isinstance(settlement, Mapping) and settlement.get("ok") is True)
        or (isinstance(scheduler, Mapping) and scheduler.get("completed") is True)
    ):
        return "committed"
    if payload.get("schema_version", LOOPX_TURN_EXECUTION_SCHEMA_VERSION) != LOOPX_TURN_EXECUTION_SCHEMA_VERSION:
        return "unknown"
    status = payload.get("status")
    terminal_uncommitted = (
        status in ("failed", "stopped", "aborted")
        or (status is None and payload.get("ok") is False)
    )
    if terminal_uncommitted and isinstance(effects, Mapping) and has_no_turn_delivery_effects(effects):
        return "zero_write"
    if (
        "schema_version" not in payload
        and status == "failed"
        and payload.get("ok") is False
        and payload.get("result_kind") in ("validation_failed", "host_failure")
        and isinstance(effects, Mapping)
        and not any(effects.get(key) is True for key in TURN_DELIVERY_EFFECT_FIELDS)
    ):
        eligibility = receipt.get("commit_eligibility") if isinstance(receipt, Mapping) else None
        if (isinstance(eligibility, Mapping) and eligibility.get("writeback") is False) or effects.get("state_written") is False:
            return "zero_write"
    return "unknown"


def _inspect_turn_native_events(
    store: object,
    actor: Mapping[str, object],
    turn: Mapping[str, object],
) -> tuple[str, list[str], list[str]]:
    """Read persisted native_loopx result events from the Chat turn event log."""
    events_after = getattr(store, "events_after", None)
    turn_id = turn.get("turn_id")
    session_id = turn.get("session_id") or actor.get("session_id")
    if (
        not callable(events_after)
        or not isinstance(turn_id, str)
        or not turn_id
        or not isinstance(session_id, str)
        or not session_id
    ):
        return "absent", [], []
    try:
        raw_events = events_after(session_id, turn_id, None)
    except (OSError, ValueError, RuntimeError):
        return "unknown", [], []
    if not isinstance(raw_events, Sequence):
        return "unknown", [], []
    primary_verdicts: list[str] = []
    replan_verdicts: list[str] = []
    primary_keys: list[str] = []
    replan_keys: list[str] = []
    for event in raw_events:
        if not isinstance(event, Mapping):
            continue
        kind = event.get("kind")
        if kind not in ("native_loopx.result", "native_loopx.replan_result"):
            continue
        payload = event.get("payload")
        verdict = classify_native_payload_effects(payload)
        resume_key = payload.get("resume_turn_key") if isinstance(payload, Mapping) else None
        if kind == "native_loopx.result":
            primary_verdicts.append(verdict)
            if isinstance(resume_key, str) and resume_key.strip():
                primary_keys.append(resume_key.strip())
        else:
            replan_verdicts.append(verdict)
            if isinstance(resume_key, str) and resume_key.strip():
                replan_keys.append(resume_key.strip())
    all_verdicts = primary_verdicts + replan_verdicts
    if "committed" in all_verdicts:
        return "committed", primary_keys, replan_keys
    if "unknown" in all_verdicts:
        return "unknown", primary_keys, replan_keys
    if primary_verdicts and all(verdict == "zero_write" for verdict in primary_verdicts):
        return "zero_write", primary_keys, replan_keys
    return "absent", primary_keys, replan_keys


def resolve_followup_journal_runtime_root(
    controller: StewardControllerProtocol | None,
    actor: Mapping[str, object],
) -> tuple[Path | None, bool]:
    """Return (runtime_root, lookup_failed) for native Turn journal reconciliation."""
    raw_registry = getattr(controller, "registry_path", None)
    raw_runtime_root = getattr(controller, "coordination_runtime_root", None)
    goal_id = actor.get("goal_id")
    if isinstance(raw_registry, Path):
        if not isinstance(goal_id, str) or not goal_id:
            return None, True
        from .steward_commands import native_goal_source

        try:
            _, goal_root = native_goal_source(controller, goal_id)
            return goal_root, False
        except (OSError, ValueError, RuntimeError):
            return None, True
    if isinstance(raw_runtime_root, Path):
        return raw_runtime_root, False
    return None, False


def _inspect_turn_native_journals(
    runtime_root: Path | None,
    *,
    actor: Mapping[str, object],
    turn: Mapping[str, object],
    attempt_turn_instance_id: str,
    primary_resume_keys: Sequence[str],
    replan_resume_keys: Sequence[str],
    exact_attempt: bool = False,
) -> str:
    """Reconcile prior native Turn journal(s) via the canonical TS journal owner."""
    if runtime_root is None:
        return "absent"
    goal_id = actor.get("goal_id")
    agent_id = actor.get("agent_id")
    if not isinstance(goal_id, str) or not goal_id or not isinstance(agent_id, str) or not agent_id:
        return "unknown"

    from ...control_plane.turn_driver.journal_store import (
        find_loopx_turn_keys_by_instance,
        load_turn_journal,
        turn_journal_path,
    )
    from ...control_plane.turn_driver.turn_journal_runtime import (
        interpret_turn_journal_projection,
    )
    from ...paths import validate_goal_id_path_segment

    instance_ids = [attempt_turn_instance_id]
    req = turn.get("loopx_request")
    if isinstance(req, Mapping):
        req_tid = req.get("turn_instance_id")
        if isinstance(req_tid, str) and req_tid and req_tid not in instance_ids:
            instance_ids.append(req_tid)

    try:
        safe_goal_id = validate_goal_id_path_segment(goal_id)
        primary_keys = list(dict.fromkeys(primary_resume_keys))
        replan_keys = list(dict.fromkeys(replan_resume_keys))
        addresses = dict.fromkeys(key for sid in instance_ids for key in (sid, sid + ".replan"))
        matches = find_loopx_turn_keys_by_instance(
            runtime_root, goal_id=goal_id, agent_id=agent_id, turn_instance_ids=list(addresses),
        )
        for inst_id in instance_ids:
            found_primary = matches[inst_id]
            if found_primary and found_primary not in primary_keys:
                primary_keys.append(found_primary)
            found_replan = matches[inst_id + ".replan"]
            if exact_attempt and (found_replan or (found_primary and found_primary not in primary_resume_keys)):
                return "unknown"
            if found_replan and found_replan not in replan_keys:
                replan_keys.append(found_replan)
    except (OSError, ValueError, RuntimeError):
        return "unknown"

    def _inspect_key(turn_key: str) -> str:
        try:
            path = turn_journal_path(runtime_root, goal_id=safe_goal_id, turn_key=turn_key)
            journal = load_turn_journal(path)
            if journal is None:
                return "absent"
            projection = interpret_turn_journal_projection(
                journal, goal_id=goal_id, agent_id=agent_id, turn_key=turn_key,
            )
        except (OSError, ValueError, RuntimeError):
            return "unknown"
        if projection.get("journal_consistent") is not True:
            return "unknown"
        recorded = projection.get("recorded_effects")
        jstatus = projection.get("journal_status")
        if (
            jstatus == "committed"
            or (isinstance(recorded, Mapping) and any(recorded.get(k) is True for k in TURN_DELIVERY_EFFECT_FIELDS))
        ):
            return "committed"
        if (
            jstatus in ("failed", "stopped", "aborted")
            and isinstance(recorded, Mapping)
            and has_no_turn_delivery_effects(recorded)
        ):
            return "zero_write"
        return "unknown"

    primary_verdicts = [v for key in primary_keys if (v := _inspect_key(key)) != "absent"]
    replan_verdicts = [v for key in replan_keys if (v := _inspect_key(key)) != "absent"]
    all_verdicts = primary_verdicts + replan_verdicts
    if "committed" in all_verdicts:
        return "committed"
    if "unknown" in all_verdicts:
        return "unknown"
    if primary_verdicts and all(verdict == "zero_write" for verdict in primary_verdicts):
        return "zero_write"
    return "absent"


def is_reconciled_zero_write_terminal_followup_turn(
    store: object,
    actor: Mapping[str, object],
    attempt_turn_instance_id: str,
    turn: Mapping[str, object],
    *,
    pre_dispatch_zero_write: bool,
    runtime_root: Path | None = None,
) -> bool:
    """Return True only when a terminal follow-up Turn is reconciled as zero-write across native records."""
    if turn.get("status") not in {"completed", "failed", "interrupted"} or has_steward_delivery_output(turn):
        return False

    pre_dispatch_verdict = "zero_write" if pre_dispatch_zero_write else "absent"
    resp = turn.get("response")
    response_resume_keys: list[str] = []
    if resp is None:
        response_verdict = "absent"
    elif isinstance(resp, Mapping):
        nl = resp.get("native_loopx")
        response_verdict = classify_native_payload_effects(nl)
        if isinstance(nl, Mapping):
            raw_key = nl.get("resume_turn_key")
            if isinstance(raw_key, str) and raw_key.strip():
                response_resume_keys.append(raw_key.strip())
    else:
        response_verdict = "unknown"

    events_verdict, event_primary_keys, event_replan_keys = _inspect_turn_native_events(store, actor, turn)
    journal_verdict = _inspect_turn_native_journals(
        runtime_root,
        actor=actor,
        turn=turn,
        attempt_turn_instance_id=attempt_turn_instance_id,
        primary_resume_keys=[*response_resume_keys, *event_primary_keys],
        replan_resume_keys=event_replan_keys,
    )

    if "committed" in (pre_dispatch_verdict, response_verdict, events_verdict, journal_verdict):
        return False
    if journal_verdict == "unknown":
        return False
    if journal_verdict == "zero_write":
        return True
    if response_verdict == "unknown" or events_verdict == "unknown":
        return False
    return "zero_write" in (pre_dispatch_verdict, response_verdict, events_verdict)

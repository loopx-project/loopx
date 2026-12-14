"""Historical codecs for the TypeScript-owned replan history policy.

The wire input contains consumed facts, never full run records or Todo prose.
Persisted observation fingerprints and legacy timestamp parsing keep their
existing Python codecs; trigger selection and history windows have one owner.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Literal

from ..effect_program import SettlementIdentity
from ..effect_runtime import MAX_REQUEST_BYTES, EffectRuntimeRejected, effect_runtime_result
from ..runtime.time import now_utc, parse_timestamp
from ..goals.goal_vision_policy import (
    DEFAULT_EFFECTIVE_TURN_REPLAN_THRESHOLD,
    normalize_effective_turn_replan_threshold,
)
from ..todos.contract import (
    normalize_todo_claimed_by, normalize_todo_id, normalize_todo_id_list,
    normalize_todo_watch_only,
)
from ..todos.resume_planning import build_todo_resume_planning_request

REPLAN_HISTORY_NEUTRAL_CLASSIFICATIONS = {
    "quota_slot_spent", "quota_slot_voided", "delivery_completion_spend_accounted_v0",
    # A rejected/no-change review or side-effect-free empty Turn archival is not
    # new work that can trigger or expire another review. Reuse these canonical
    # writeback values for history projection, retained ACK windows and lane selection.
    "replan_noop", "repair_noop", "side_effect_free_turn_archived",
}


# Request-local evidence, never a stored trigger. Both the dry run and the real
# Turn rebuild it, then Quota independently verifies the original settlement.
_progress_ends: ContextVar[tuple[Path, str | None, tuple[SettlementIdentity, ...]] | None] = ContextVar(
    "bounded_progress_ends", default=None,
)


@contextmanager
def bounded_progress_review(
    runtime_root: Path, instance: str | None, ends: tuple[SettlementIdentity, ...],
) -> Iterator[None]:
    token = _progress_ends.set((runtime_root.resolve(), instance, ends))
    try:
        yield
    finally:
        _progress_ends.reset(token)


def effective_turn_cadence_context(
    goal: dict[str, Any],
    runtime_root: Path | None,
    *,
    registry_path: Path | None = None,
    goal_ref: dict[str, str] | None = None,
    source_admission: dict[str, Any] | None = None,
    tolerate_malformed_history: bool = False,
) -> dict[str, Any] | None:
    """Encode a Goal whose live cadence was resolved by the caller."""
    profile = goal.get("execution_profile") or {}
    threshold = profile.get("replan_after_effective_turns")
    scope = _progress_ends.get()
    if goal_ref is None and goal.get("goal_instance_id"):
        goal_ref = {"goal_id": goal["id"], "goal_instance_id": goal["goal_instance_id"]}
    ends = ()
    if (scope and runtime_root is not None and scope[0] == runtime_root.resolve()
            and scope[1] == (goal_ref or {}).get("goal_instance_id")):
        ends = tuple(end for end in scope[2] if end.goal_id == goal.get("id"))
    if threshold is None and not ends:
        return None
    if threshold is not None:
        threshold = normalize_effective_turn_replan_threshold(threshold)
    if runtime_root is None or not goal.get("id"):
        raise ValueError("effective Turn cadence requires the Goal settlement runtime")
    return {
        "registry_path": registry_path,
        "goal_ref": goal_ref,
        "source_admission": source_admission,
        "threshold": threshold,
        **({"bounded_progress": ends} if ends else {}),
        "settlement_source": {
            "runtime_root": str(runtime_root.resolve()),
            "goal_id": goal["id"],
            **(
                {"tolerate_malformed_history": True}
                if tolerate_malformed_history
                else {}
            ),
        },
    }


def _timestamp(value: Any) -> float | None:
    parsed = parse_timestamp(value)
    return parsed.timestamp() if parsed is not None else None


def _assemble_run_fact(
    run: Mapping[str, Any],
    ack_recorded: Callable[..., bool],
    *,
    run_history_agent_id: Callable[[Mapping[str, Any]], str | None],
    run_history_monitor_target: Callable[[Mapping[str, Any]], dict[str, Any] | None],
    progress_turn_instance_id: Callable[[Mapping[str, Any]], str | None],
    progress_observation_from_run: Callable[[Mapping[str, Any]], Any],
    normalize_agent_fn: Callable[[object], str | None],
    timestamp_fn: Callable[[Any], float | None],
) -> dict[str, Any]:
    raw_classification = run.get("classification")
    classification = (
        raw_classification.strip()
        if type(raw_classification) is str
        else str(raw_classification or "").strip()
    )
    raw_public_agent = run.get("agent_id")
    public_agent_id = (
        raw_public_agent.strip() or None
        if type(raw_public_agent) is str
        else (str(raw_public_agent or "").strip() or None)
    )
    resolved_agent_id = (
        public_agent_id
        if public_agent_id is not None
        else run_history_agent_id(run)
    )
    raw_generated_at = run.get("generated_at")
    generated_at = (
        raw_generated_at
        if type(raw_generated_at) is str
        else str(raw_generated_at or "")
    )
    # In replan_history.ts, run.observedAt and run.monitor are consulted only
    # for `quota_monitor_poll` rows; emitting null on other classifications
    # avoids redundant timestamp parsing and 7-field null monitor dicts while
    # preserving exact TypeScript reducer behavior.
    if classification == "quota_monitor_poll":
        target = run_history_monitor_target(run) or {}
        event = run.get("monitor_event")
        event = event if (type(event) is dict or isinstance(event, dict)) else {}
        observed_at = timestamp_fn(raw_generated_at)
        monitor_payload: dict[str, Any] | None = {
            "target_id": str(target.get("target_id") or "").strip() or None,
            "target_schema": target.get("schema_version"),
            "mode": str(target.get("monitor_mode") or "").strip() or None,
            "material_change": (
                event.get("material_change")
                if isinstance(event.get("material_change"), bool) else None
            ),
            "frontier": str(target.get("frontier_identity") or "") or None,
            "todo_id": str(run.get("todo_id") or event.get("todo_id") or "").strip() or None,
            "target_key": str(run.get("target_key") or event.get("target_key") or "").strip() or None,
        }
    else:
        observed_at = None
        monitor_payload = None
    fact: dict[str, Any] = {
        "agent_id": resolved_agent_id,
        "monitor_agent_id": normalize_agent_fn(resolved_agent_id),
        "public_agent_id": public_agent_id,
        "classification": classification,
        "generated_at": generated_at,
        "observed_at": observed_at,
        "turn_id": progress_turn_instance_id(run),
        "accepted_ack": ack_recorded(run),
        "progress": progress_observation_from_run(run),
        "monitor": monitor_payload,
    }
    if "goal_ref" in run:
        fact["goal_ref"] = run["goal_ref"]
    raw_blocked_retry = run.get("blocked_retry")
    if type(raw_blocked_retry) is dict or isinstance(raw_blocked_retry, dict):
        fact["todo_id"] = run.get("todo_id")
        fact["blocked_retry"] = raw_blocked_retry
        fact["delivery_outcome"] = run.get("delivery_outcome")
    return fact


def _run_fact(run: Mapping[str, Any], ack_recorded: Callable[..., bool]) -> dict[str, Any]:
    # Lazy imports keep the existing public codecs callable without an import cycle.
    from .autonomous_replan_obligation import run_history_agent_id, run_history_monitor_target
    from .progress_observation import _progress_turn_instance_id, progress_observation_from_run

    return _assemble_run_fact(
        run,
        ack_recorded,
        run_history_agent_id=run_history_agent_id,
        run_history_monitor_target=run_history_monitor_target,
        progress_turn_instance_id=_progress_turn_instance_id,
        progress_observation_from_run=progress_observation_from_run,
        normalize_agent_fn=normalize_todo_claimed_by,
        timestamp_fn=_timestamp,
    )


def _build_run_facts(
    runs: Iterable[Mapping[str, Any]],
    ack_recorded: Callable[..., bool],
) -> list[dict[str, Any]]:
    from .autonomous_replan_obligation import run_history_agent_id, run_history_monitor_target
    from .progress_observation import _progress_turn_instance_id, progress_observation_from_run

    claimed_cache: dict[str, str | None] = {}
    ts_cache: dict[str | None, float | None] = {}

    def cached_agent(value: object) -> str | None:
        if isinstance(value, str):
            cached = claimed_cache.get(value)
            if cached is not None or value in claimed_cache:
                return cached
            normalized = normalize_todo_claimed_by(value)
            claimed_cache[value] = normalized
            return normalized
        return normalize_todo_claimed_by(value)

    def cached_timestamp(value: Any) -> float | None:
        if value is None or isinstance(value, str):
            cached = ts_cache.get(value)
            if cached is not None or value in ts_cache:
                return cached
            parsed = _timestamp(value)
            ts_cache[value] = parsed
            return parsed
        return _timestamp(value)

    return [
        _assemble_run_fact(
            row,
            ack_recorded,
            run_history_agent_id=run_history_agent_id,
            run_history_monitor_target=run_history_monitor_target,
            progress_turn_instance_id=_progress_turn_instance_id,
            progress_observation_from_run=progress_observation_from_run,
            normalize_agent_fn=cached_agent,
            timestamp_fn=cached_timestamp,
        )
        for row in runs
        if type(row) is dict or isinstance(row, Mapping)
    ]


def _todo_facts(value: Any, *, include_resume: bool, frontier: bool = False) -> dict[str, Any]:
    value = value if isinstance(value, dict) else {}
    raw_monitors = value.get("monitor_open_items")
    monitors = []
    for item in raw_monitors if isinstance(raw_monitors, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            raw_count = item.get("consecutive_no_change") or 0
            count = int(raw_count) if frontier else int(str(raw_count))
        except (TypeError, ValueError):
            count = 0
        monitors.append({
            # Frontier trigger identities are existing read labels, not a
            # canonical execution lookup. Preserve the caller's public shape.
            "id": item.get("todo_id") if frontier else normalize_todo_id(item.get("todo_id")),
            "claim": normalize_todo_claimed_by(item.get("claimed_by")),
            "public_claim": str(item.get("claimed_by") or "").strip() or None,
            "target": str(item.get("target_key") or item.get("todo_id") or "monitor").strip(),
            "target_key": str(item.get("target_key") or "").strip() or None,
            "watch_only": normalize_todo_watch_only(item.get("watch_only")) is True,
            "no_change_count": count,
            "due_at": _timestamp(item.get("next_due_at")),
            "expires_at": _timestamp(item.get("expires_at")),
            **({"last_checked_at": item["last_checked_at"]}
                if frontier and _timestamp(item.get("last_checked_at")) is not None else {}),
        })
    raw_advancements = value.get("executable_backlog_items")
    if not isinstance(raw_advancements, list):
        raw_advancements = value.get("items")
    advancements = [{
        "status": str(item.get("status") or "").strip().lower(),
        "task_class": str(item.get("task_class") or "").strip(),
        "claim": str(item.get("claimed_by") or "").strip() or None,
    } for item in (raw_advancements or []) if isinstance(item, dict)]
    # The existing resume codec is shared. TS composes the planner in-process;
    # Python must not make a second RPC or decide which monitor blocks replan.
    resume = build_todo_resume_planning_request(value) if include_resume else None
    if resume:
        for source in resume["sources"].values():
            for entry in source:
                payload = entry["payload"]
                # Resume planning tests truthiness of text, not its content.
                payload["text"] = "item" if payload.get("text") else ""
                payload["claimed_by"] = normalize_todo_claimed_by(payload.get("claimed_by"))
                condition = payload.get("resume_condition")
                condition = condition if isinstance(condition, dict) else {}
                payload["blocking_monitor_todo_id"] = normalize_todo_id(
                    payload.get("blocking_monitor_todo_id")
                    or condition.get("target_todo_id") or condition.get("target"))
                payload["successor_todo_ids"] = normalize_todo_id_list(payload.get("successor_todo_ids"))
                entry["payload"] = {key: payload[key] for key in (
                    "index", "text", "task_class", "todo_id", "claimed_by", "archive_state",
                    "resume_when", "resume_ready", "resume_condition",
                    "blocking_monitor_todo_id", "successor_todo_ids",
                ) if key in payload}
    return {"monitors": monitors, "advancements": advancements, "resume": resume}


def project_replan_history(
    runs: Iterable[Mapping[str, Any]] = (), *,
    operation: Literal["all", "progress", "periodic", "monitor_streak", "frontier_monitor_streak"] = "all",
    agent_id: str | None = None, agent_todos: Any = None,
    ack_recorded: Callable[..., bool] | None = None,
    neutral_classifications: set[str] | None = None,
    stall_threshold: int = 2,
    periodic_threshold: int = DEFAULT_EFFECTIVE_TURN_REPLAN_THRESHOLD,
    monitor_threshold: int = 6, streak_threshold: int = 5,
    monitor_schema: str = "dead_monitor_repeat_v0",
    effective_turn_cadence: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if ack_recorded is None:
        from .autonomous_replan_ack import autonomous_replan_ack_recorded
        ack_recorded = autonomous_replan_ack_recorded
    facts = _build_run_facts(runs, ack_recorded)
    needs_resume = operation == "all" and any(
        row["monitor"] is not None
        and row["monitor"]["mode"] == "blocked_successor_wait_without_material_transition"
        for row in facts)
    params: dict[str, Any] = {
        "schema_version": "replan_history_request_v0", "operation": operation,
        "runs": facts,
        "agent_id": str(agent_id or "").strip() or None,
        "monitor_agent_id": normalize_todo_claimed_by(agent_id),
        "neutral_classifications": sorted(REPLAN_HISTORY_NEUTRAL_CLASSIFICATIONS
            if neutral_classifications is None else neutral_classifications),
        "stall_threshold": max(2, int(stall_threshold)),
        "periodic_threshold": periodic_threshold, "monitor_threshold": monitor_threshold,
        "streak_threshold": streak_threshold, "monitor_schema": monitor_schema,
        "todos": _todo_facts(agent_todos, include_resume=needs_resume,
                             frontier=operation == "frontier_monitor_streak"),
    }
    if operation in {"monitor_streak", "frontier_monitor_streak"}:
        # Carry one observation for the complete current source. Expiry is
        # interpreted by the shared TypeScript Monitor owner, not this codec.
        params["observed_at"] = now_utc().timestamp()
    if operation in {"all", "periodic"}:
        # Preserve the native retry's microsecond deadline; TS reuses the
        # settlement owner instead of a second expiry policy or bridge call.
        params["retry_observed_at"] = now_utc().isoformat()
    if effective_turn_cadence is not None:
        ends = [
            {"turn_instance_id": end.turn_instance_id, "todo_id": end.todo_id, "effect_id": end.effect_id}
            for end in effective_turn_cadence.get("bounded_progress", ())
            if end.agent_id == params["agent_id"] and operation in {"all", "periodic"}
        ]
        if ends:
            params["bounded_progress"] = ends
        threshold = effective_turn_cadence["threshold"]
        if threshold is not None:
            params["periodic_threshold"] = threshold
            params["settlement_source"] = effective_turn_cadence["settlement_source"]
        elif ends:
            # Older Goals still count public runs. Verify only the supplied
            # checkpoints against Quota, preserving the existing cadence.
            params["settlement_source"] = {**effective_turn_cadence["settlement_source"], "checkpoints_only": True}
    try:
        if effective_turn_cadence is None or "settlement_source" not in params:
            result = project_replan_request(params)
        else:
            result = _project_admitted_replan_request(params, effective_turn_cadence)
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, dict) or result.get("schema_version") != "replan_history_result_v0":
        raise RuntimeError("TypeScript replan history shape mismatch")
    trigger = result.get("trigger")
    if trigger is not None and not isinstance(trigger, dict):
        raise RuntimeError("TypeScript replan history trigger mismatch")
    return trigger


def _project_admitted_replan_request(params: dict[str, Any], context: dict[str, Any]) -> Any:
    # One live admission and one snapshot cover all Turns. Borrow an enclosing
    # refresh transaction instead of releasing its source/index locks early.
    from ..quota.accounting_admission import quota_accounting_admission

    source = dict(params["settlement_source"])
    goal_ref = context.get("goal_ref")

    def invoke(admission: dict[str, Any] | None, *, borrow: bool) -> Any:
        admitted_source = dict(source)
        if goal_ref is not None:
            admitted_source["goal_ref"] = goal_ref
        if admission is not None:
            admitted_source["source_admission"] = admission
            admitted_source["borrow_source_admission"] = borrow
        return project_replan_request({**params, "settlement_source": admitted_source})

    if context.get("source_admission") is not None:
        return invoke(context["source_admission"], borrow=True)
    with quota_accounting_admission(
        runtime_root=Path(source["runtime_root"]),
        registry_path=context.get("registry_path"),
        goal_id=source["goal_id"],
        goal_ref=goal_ref,
        operation="replan-history-read",
        lock_legacy_index=False,
    ) as admission:
        return invoke(admission, borrow=False)


def project_replan_request(params: dict[str, Any], *, method: str = "work_item.replan_history") -> Any:
    # Same serialization as the bridge. Reserve envelope overhead; the limit is
    # a wire budget, not permission to drop older evidence or duplicate TS policy.
    encoded = json.dumps(params, separators=(",", ":")).encode()
    if len(encoded) <= MAX_REQUEST_BYTES // 2:
        return effect_runtime_result(f"{method}.project", params)
    # Local same-UID runtime only. The private directory survives runtime retries
    # and is removed on success/rejection. This snapshot is never durable state.
    with TemporaryDirectory(prefix="loopx-replan-history-") as directory:
        path = Path(directory) / "request.json"
        with path.open("xb") as handle:
            path.chmod(0o600)
            handle.write(encoded)
        return effect_runtime_result(f"{method}.project_snapshot", {
            "schema_version": "replan_history_snapshot_v0",
            "path": str(path), "byte_count": len(encoded),
            "sha256": hashlib.sha256(encoded).hexdigest(),
        })

"""Autonomous replan status projections inside the `status` bounded context."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..work_items.replan_history_codec import (
    REPLAN_HISTORY_NEUTRAL_CLASSIFICATIONS as _NEUTRAL_CLASSIFICATIONS,
)

from ..runtime.public_safety import public_safe_compact_text
from ..work_items.autonomous_replan_ack import (
    AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW,
    autonomous_replan_ack_recorded,
    latest_autonomous_replan_ack_for_projection as _latest_autonomous_replan_ack_for_projection,
)
from ..work_items.autonomous_replan_obligation import (
    AUTONOMOUS_REPLAN_STALL_THRESHOLD,
    autonomous_replan_obligation_from_runs as _autonomous_replan_obligation_from_runs,
    autonomous_replan_periodic_review_from_runs as _autonomous_replan_periodic_review_from_runs,
    build_autonomous_replan_obligation as _build_autonomous_replan_obligation,
    run_history_monitor_wait_already_acknowledged as _run_history_monitor_wait_already_acknowledged,
)

AUTONOMOUS_RUN_HISTORY_NEUTRAL_CLASSIFICATIONS = _NEUTRAL_CLASSIFICATIONS


DEAD_MONITOR_REPEAT_THRESHOLD = 6
DEAD_MONITOR_REPEAT_SCHEMA_VERSION = "dead_monitor_repeat_v0"
AUTONOMOUS_REPLAN_SCHEMA_VERSION = "autonomous_replan_obligation_v0"
AUTONOMOUS_REPLAN_PERIODIC_RUN_THRESHOLD = AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW


def build_autonomous_replan_obligation(
    evidence: list[dict[str, Any]],
    *,
    agent_todos: dict[str, Any] | None,
) -> dict[str, Any] | None:
    return _build_autonomous_replan_obligation(
        evidence,
        agent_todos=agent_todos,
        public_safe_compact_text=public_safe_compact_text,
        autonomous_replan_schema_version=AUTONOMOUS_REPLAN_SCHEMA_VERSION,
        autonomous_replan_stall_threshold=AUTONOMOUS_REPLAN_STALL_THRESHOLD,
        dead_monitor_repeat_threshold=DEAD_MONITOR_REPEAT_THRESHOLD,
        dead_monitor_repeat_schema_version=DEAD_MONITOR_REPEAT_SCHEMA_VERSION,
    )


def run_history_monitor_wait_already_acknowledged(
    latest_runs: list[dict[str, Any]] | None,
    *,
    signal_count: int,
) -> bool:
    return _run_history_monitor_wait_already_acknowledged(
        latest_runs,
        signal_count=signal_count,
        autonomous_replan_ack_recorded=autonomous_replan_ack_recorded,
        neutral_classifications=AUTONOMOUS_RUN_HISTORY_NEUTRAL_CLASSIFICATIONS,
    )


def latest_autonomous_replan_ack_for_projection(
    latest_runs: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    return _latest_autonomous_replan_ack_for_projection(
        latest_runs,
        neutral_classifications=AUTONOMOUS_RUN_HISTORY_NEUTRAL_CLASSIFICATIONS,
    )


def autonomous_replan_periodic_review_from_runs(
    latest_runs: list[dict[str, Any]] | None,
    *,
    agent_todos: dict[str, Any] | None,
) -> dict[str, Any] | None:
    return _autonomous_replan_periodic_review_from_runs(
        latest_runs,
        agent_todos=agent_todos,
        autonomous_replan_ack_recorded=autonomous_replan_ack_recorded,
        neutral_classifications=AUTONOMOUS_RUN_HISTORY_NEUTRAL_CLASSIFICATIONS,
        periodic_run_threshold=AUTONOMOUS_REPLAN_PERIODIC_RUN_THRESHOLD,
        build_autonomous_replan_obligation=build_autonomous_replan_obligation,
    )


def autonomous_replan_obligation_from_runs(
    latest_runs: list[dict[str, Any]] | None,
    *,
    agent_todos: dict[str, Any] | None,
    agent_id: str | None = None,
    external_progress_review: Mapping[str, Any] | None = None,
    effective_turn_cadence: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    return _autonomous_replan_obligation_from_runs(
        latest_runs,
        agent_todos=agent_todos,
        agent_id=agent_id,
        external_progress_review=external_progress_review,
        effective_turn_cadence=effective_turn_cadence,
        autonomous_replan_ack_recorded=autonomous_replan_ack_recorded,
        neutral_classifications=AUTONOMOUS_RUN_HISTORY_NEUTRAL_CLASSIFICATIONS,
        build_autonomous_replan_obligation=build_autonomous_replan_obligation,
        autonomous_replan_stall_threshold=AUTONOMOUS_REPLAN_STALL_THRESHOLD,
        dead_monitor_repeat_threshold=DEAD_MONITOR_REPEAT_THRESHOLD,
        dead_monitor_repeat_schema_version=DEAD_MONITOR_REPEAT_SCHEMA_VERSION,
        periodic_run_threshold=AUTONOMOUS_REPLAN_PERIODIC_RUN_THRESHOLD,
    )


def derive_open_replan_obligation_inventory(
    *,
    runtime_root: Any,
    goal_id: str,
    goal: Mapping[str, Any],
    state_text: str = "",
    goal_ref: Mapping[str, str] | None = None,
    registry_path: Any = None,
    source_admission: Mapping[str, Any] | None = None,
    session_stride: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive open replan obligations from the authoritative quota run-history ledger."""
    del state_text
    from pathlib import Path

    from ...history import load_index_snapshot
    from ..goals.goal_vision_policy import DEFAULT_EFFECTIVE_TURN_REPLAN_THRESHOLD
    from ..runtime.time import chronology_key
    from ..work_items.autonomous_replan_obligation import run_history_agent_id
    from ..work_items.replan_history_codec import effective_turn_cadence_context

    from ..turn_driver.managed_operator_policy import (
        active_managed_session_stride_agent_id,
        resolve_goal_managed_stride_override,
    )

    resolved_runtime_root = Path(runtime_root) if runtime_root is not None else None
    base_goal_payload = dict(goal) if isinstance(goal, Mapping) else {}
    base_goal_payload.setdefault("id", goal_id)

    def _cadence_context_for(
        *,
        effective_session_stride: Mapping[str, Any] | None,
        target_agent_id: str | None,
        allow_scoped_session: bool,
    ) -> dict[str, Any] | None:
        if resolved_runtime_root is None:
            return None
        candidate_goal = dict(base_goal_payload)
        raw_profile = candidate_goal.get("execution_profile")
        profile = dict(raw_profile) if isinstance(raw_profile, Mapping) else {}
        if (
            "replan_after_completed_todos" not in profile
            and "replan_after_effective_turns" not in profile
        ):
            has_managed_stride, managed_cadence, managed_yardstick = resolve_goal_managed_stride_override(
                candidate_goal,
                session_stride=effective_session_stride,
                agent_id=target_agent_id,
                allow_scoped_session=allow_scoped_session,
            )
            if has_managed_stride:
                if managed_cadence is not None:
                    profile["replan_after_effective_turns"] = managed_cadence
                    if "yardstick_enabled" not in profile and managed_yardstick is True:
                        profile["yardstick_enabled"] = True
                    candidate_goal["execution_profile"] = profile
            else:
                profile["replan_after_effective_turns"] = (
                    DEFAULT_EFFECTIVE_TURN_REPLAN_THRESHOLD
                )
                candidate_goal["execution_profile"] = profile
        return effective_turn_cadence_context(
            candidate_goal,
            resolved_runtime_root,
            registry_path=Path(registry_path) if registry_path is not None else None,
            goal_ref=dict(goal_ref) if goal_ref is not None else None,
            source_admission=(
                dict(source_admission) if source_admission is not None else None
            ),
        )

    scoped_agent_id = (
        active_managed_session_stride_agent_id(goal_id)
        if session_stride is None
        else None
    )
    effective_turn_cadence = _cadence_context_for(
        effective_session_stride=session_stride,
        target_agent_id=None,
        allow_scoped_session=scoped_agent_id is None,
    )
    scoped_effective_turn_cadence = (
        _cadence_context_for(
            effective_session_stride=None,
            target_agent_id=scoped_agent_id,
            allow_scoped_session=True,
        )
        if scoped_agent_id is not None
        else None
    )

    # Replan obligation derivation inspects recorded decision history only;
    # artifact existence is a separate read-time filesystem observation.
    runs = load_index_snapshot(
        runtime_root / "goals" / goal_id / "runs" / "index.jsonl",
        include_artifact_status=False,
    ).records
    if goal_ref is not None:
        runs = [run for run in runs if run.get("goal_ref") == dict(goal_ref)]
    newest_first_runs = [
        run
        for _, run in sorted(
            enumerate(runs),
            key=lambda item: (*chronology_key(item[1].get("generated_at")), item[0]),
            reverse=True,
        )
    ]
    agent_ids = sorted(
        {
            agent_id
            for run in newest_first_runs
            if isinstance(run, dict)
            if (agent_id := run_history_agent_id(run)) is not None
        }
    )
    obligations_by_agent = {
        agent_id: obligation
        for agent_id in agent_ids
        if (
            obligation := autonomous_replan_obligation_from_runs(
                newest_first_runs,
                agent_todos=None,
                agent_id=agent_id,
                effective_turn_cadence=(
                    scoped_effective_turn_cadence
                    if scoped_agent_id is not None and agent_id == scoped_agent_id
                    else effective_turn_cadence
                ),
            )
        )
    }
    derived: dict[str, Any] = {}
    if obligations_by_agent:
        derived["autonomous_replan_obligations_by_agent"] = obligations_by_agent
    goal_level = autonomous_replan_obligation_from_runs(
        newest_first_runs,
        agent_todos=None,
        effective_turn_cadence=effective_turn_cadence,
    )
    if goal_level:
        derived["autonomous_replan_obligation"] = goal_level
    return derived


def open_replan_obligation_inventory(
    *,
    goal_id: str,
    registered_agents: list[str],
    status_item: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Derive typed open, required replan obligation inventory entries for amendment checks."""
    from ..goals.goal_frontier import (
        AUTONOMOUS_REPLAN_OBLIGATION_SCHEMA_VERSION,
        autonomous_replan_is_required,
        autonomous_replan_scope_decision,
    )
    from ..work_items.autonomous_replan_obligation import ensure_replan_novelty_policy

    item = status_item if isinstance(status_item, Mapping) else {}
    candidates: list[dict[str, Any]] = []
    by_agent = item.get("autonomous_replan_obligations_by_agent")
    if isinstance(by_agent, Mapping):
        candidates.extend(
            dict(value) for value in by_agent.values() if isinstance(value, Mapping)
        )
    goal_level = item.get("autonomous_replan_obligation")
    if isinstance(goal_level, Mapping):
        candidates.append(dict(goal_level))

    inventory: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        normalized = ensure_replan_novelty_policy(candidate)
        if not autonomous_replan_is_required(normalized):
            continue
        obligation_id = normalized.get("obligation_id")
        if not obligation_id or obligation_id in inventory:
            continue
        bound_agent_ids = [
            agent_id
            for agent_id in registered_agents
            if autonomous_replan_scope_decision(
                normalized,
                agent_id=agent_id,
                registered_agent_ids=registered_agents,
            ).get("applies")
        ]
        inventory[str(obligation_id)] = {
            "schema_version": AUTONOMOUS_REPLAN_OBLIGATION_SCHEMA_VERSION,
            "obligation_id": str(obligation_id),
            "goal_id": goal_id,
            "required": True,
            "bound_agent_ids": bound_agent_ids,
        }
    return list(inventory.values())

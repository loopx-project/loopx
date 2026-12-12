from __future__ import annotations

from typing import Any

from collections.abc import Callable, Iterator

from ..work_items.delivery_outcome import (
    MATERIAL_DELIVERY_OUTCOMES,
    PROGRESS_DELIVERY_OUTCOMES,
)
from ..work_items.progress_result import PROGRESS_OBSERVATION_SCHEMA_VERSION, ProgressResultClass
from ..work_items.autonomous_replan_ack import (
    AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK,
    autonomous_replan_ack_recorded,
    qualify_settlement_history,
)
from ..work_items.autonomous_replan_obligation import run_history_agent_id
from ..work_items.replan_history_codec import REPLAN_HISTORY_NEUTRAL_CLASSIFICATIONS
from .time import now_utc_iso

GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION = "goal_semantic_history_v0"
SEMANTIC_CONTEXT_RUN_FIELDS = (
    "latest_lane_step_run",
    "latest_agent_vision_run",
    "latest_vision_checkpoint_run",
    "latest_outcome_vision_checkpoint_run",
    "latest_autonomous_replan_ack_run",
    "latest_replan_ack_feedback_run",
    "latest_material_milestone_run",
    "latest_evidence_delivery_run",
)
SEMANTIC_CONTEXT_RUN_PAYLOAD_FIELDS = {
    "latest_lane_step_run": ("generated_at", "json_path", "goal_id", "agent_id", "recommended_action_resolution"),
    "latest_agent_vision_run": (
        "generated_at",
        "agent_id",
        "agent_vision",
    ),
    "latest_vision_checkpoint_run": (
        "generated_at",
        "agent_id",
        "vision_checkpoint",
    ),
    "latest_outcome_vision_checkpoint_run": (
        "generated_at",
        "agent_id",
        "agent_vision",
        "vision_checkpoint",
    ),
    "latest_autonomous_replan_ack_run": (
        "generated_at",
        "agent_id",
        "autonomous_replan_ack",
    ),
    "latest_replan_ack_feedback_run": (
        "generated_at",
        "agent_id",
        "replan_ack_feedback",
    ),
    "latest_material_milestone_run": (
        "generated_at",
        "agent_id",
        "classification",
        "delivery_outcome",
    ),
    "latest_evidence_delivery_run": (
        "generated_at",
        "run_id",
        "goal_id",
        "agent_id",
        "todo_id",
        "delivery_outcome",
        "progress_observation",
    ),
}
OWNER_CORRECTION_RUN_PAYLOAD_FIELDS = (
    "generated_at",
    "agent_id",
    "classification",
    "human_reward",
)
OUTCOME_VISION_CHECKPOINT_TRIGGER_KINDS = {
    "autonomous_replan_recorded",
    "material_delivery_outcome",
}


RunCompactor = Callable[[dict[str, Any]], dict[str, Any]]


_SLOT_LANE_STEP = 1 << 0
_SLOT_VISION_CHECKPOINT = 1 << 1
_SLOT_AGENT_VISION = 1 << 2
_SLOT_OUTCOME_CHECKPOINT = 1 << 3
_SLOT_REPLAN_ACK = 1 << 4
_SLOT_REPLAN_FEEDBACK = 1 << 5
_SLOT_MATERIAL_MILESTONE = 1 << 6
_SLOT_EVIDENCE_DELIVERY = 1 << 7
_CHECKPOINT_SLOTS = _SLOT_VISION_CHECKPOINT | _SLOT_AGENT_VISION | _SLOT_OUTCOME_CHECKPOINT
_ALL_AGENT_SLOTS = (1 << 8) - 1


def _agent_id_for_run(run: dict[str, Any]) -> str:
    raw_agent = run.get("agent_id")
    if isinstance(raw_agent, str) and raw_agent:
        return raw_agent.strip()
    if raw_agent:
        return str(raw_agent).strip()
    checkpoint = run.get("vision_checkpoint")
    if isinstance(checkpoint, dict):
        checkpoint_agent = checkpoint.get("agent_id")
        if checkpoint_agent:
            return str(checkpoint_agent).strip()
    vision = run.get("agent_vision")
    if isinstance(vision, dict):
        vision_agent = vision.get("agent_id")
        if vision_agent:
            return str(vision_agent).strip()
    return ""


def _run_retires_agent_vision(run: dict[str, Any]) -> bool:
    checkpoint = run.get("vision_checkpoint")
    return bool(
        isinstance(checkpoint, dict)
        and checkpoint.get("satisfied") is True
        and str(checkpoint.get("decision") or "").strip() == "retired_or_superseded"
    )


def _run_has_outcome_vision_checkpoint(run: dict[str, Any]) -> bool:
    checkpoint = run.get("vision_checkpoint")
    if not isinstance(checkpoint, dict):
        return False
    return any(
        isinstance(trigger, dict)
        and str(trigger.get("kind") or "").strip()
        in OUTCOME_VISION_CHECKPOINT_TRIGGER_KINDS
        for trigger in (checkpoint.get("triggers") or [])
    )


def _is_evidence_delivery_run(run: dict[str, Any]) -> bool:
    if run.get("delivery_outcome") not in PROGRESS_DELIVERY_OUTCOMES:
        return False
    observation = run.get("progress_observation")
    if not isinstance(observation, dict):
        return False
    todo_id = run.get("todo_id")
    evidence_ids = observation.get("evidence_ids")
    return bool(
        observation.get("schema_version") == PROGRESS_OBSERVATION_SCHEMA_VERSION
        and observation.get("result_class") == ProgressResultClass.ADVANCED.value
        and todo_id
        and observation.get("work_item_id") == todo_id
        and isinstance(evidence_ids, list)
        and evidence_ids
        and all(isinstance(ref, str) and ref.strip() for ref in evidence_ids)
    )


def _qualify_minimal_semantic_candidates(
    runs: list[dict[str, Any]],
    *,
    retry_candidates: list[tuple[int, dict[str, Any]]],
    outcome_candidates: dict[str, list[tuple[int, dict[str, Any]]]],
    milestone_candidates: dict[str, list[tuple[int, dict[str, Any]]]],
    observed_at: str,
) -> tuple[frozenset[int], frozenset[int]]:
    needed: set[int] = {index for index, _ in retry_candidates}
    for group in (outcome_candidates, milestone_candidates):
        for candidates in group.values():
            for index, run in candidates:
                if run.get("replan_obligation_id"):
                    needed.add(index)
    if not needed:
        return frozenset(), frozenset()
    subset_indices = sorted(needed)
    qualification = qualify_settlement_history(
        [runs[index] for index in subset_indices],
        observed_at=observed_at,
    )
    return (
        frozenset(subset_indices[pos] for pos in qualification.accepted_blocked_replans),
        frozenset(subset_indices[pos] for pos in qualification.active_turn_retries),
    )


def _resolve_replan_filtered_slot(
    contexts: dict[str, dict[str, Any]],
    candidates_by_agent: dict[str, list[tuple[int, dict[str, Any]]]],
    *,
    field: str,
    accepted_blocked_replans: frozenset[int],
) -> None:
    for agent_id, candidates in candidates_by_agent.items():
        for index, run in candidates:
            if index not in accepted_blocked_replans:
                contexts[agent_id][field] = run
                break


def goal_semantic_history_from_runs(
    runs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Select time-bounded control semantics from newest-first run history.

    The result grows with participating agents and currently waiting Todos,
    not heartbeat count. Recent drill-down rows remain a separate strictly
    bounded list.
    """

    from ..work_items.recommendation_source_io import recommendation_run_decision

    contexts: dict[str, dict[str, Any]] = {}
    agent_masks: dict[str, int] = {}
    latest_owner_correction_run: dict[str, Any] | None = None
    seen_retry_todos: set[tuple[str, str]] = set()
    retry_candidates: list[tuple[int, dict[str, Any]]] = []
    outcome_candidates: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    milestone_candidates: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    observed_at = now_utc_iso()

    for index, run in enumerate(runs):
        if latest_owner_correction_run is None and isinstance(
            run.get("human_reward"), dict
        ):
            latest_owner_correction_run = run

        agent_id = _agent_id_for_run(run)
        if not agent_id:
            continue
        raw_todo = run.get("todo_id")
        if raw_todo:
            todo_id = raw_todo.strip() if isinstance(raw_todo, str) else str(raw_todo).strip()
            if todo_id:
                raw_cls = run.get("classification")
                classification = raw_cls if isinstance(raw_cls, str) else str(raw_cls or "")
                if not classification.startswith(("quota_slot_", "quota_scheduler_")):
                    key = (agent_id, todo_id)
                    if key not in seen_retry_todos:
                        seen_retry_todos.add(key)
                        if "blocked_retry" in run:
                            retry_candidates.append((index, run))

        context = contexts.get(agent_id)
        if context is None:
            context = {"agent_id": agent_id}
            contexts[agent_id] = context
            mask = 0
        else:
            mask = agent_masks.get(agent_id, 0)
            if mask == _ALL_AGENT_SLOTS:
                continue

        if (
            not (mask & _SLOT_LANE_STEP)
            and "recommended_action_resolution" in run
            and run.get("agent_id") == agent_id
            and recommendation_run_decision(run) is not None
        ):
            context["latest_lane_step_run"] = run
            mask |= _SLOT_LANE_STEP

        checkpoint = (
            run.get("vision_checkpoint")
            if (mask & _CHECKPOINT_SLOTS) != _CHECKPOINT_SLOTS
            else None
        )
        if not (mask & _SLOT_VISION_CHECKPOINT) and isinstance(checkpoint, dict):
            context["latest_vision_checkpoint_run"] = run
            mask |= _SLOT_VISION_CHECKPOINT

        if not (mask & _SLOT_AGENT_VISION):
            if (
                isinstance(checkpoint, dict)
                and checkpoint.get("satisfied") is True
                and str(checkpoint.get("decision") or "").strip() == "retired_or_superseded"
            ):
                context["vision_retired_at"] = run.get("generated_at")
                mask |= _SLOT_AGENT_VISION
            elif isinstance(run.get("agent_vision"), dict):
                context["latest_agent_vision_run"] = run
                mask |= _SLOT_AGENT_VISION

        if (
            not (mask & _SLOT_OUTCOME_CHECKPOINT)
            and isinstance(checkpoint, dict)
            and _run_has_outcome_vision_checkpoint(run)
        ):
            if run.get("replan_obligation_id"):
                outcome_candidates.setdefault(agent_id, []).append((index, run))
            else:
                pending = outcome_candidates.get(agent_id)
                if pending is not None:
                    pending.append((index, run))
                else:
                    context["latest_outcome_vision_checkpoint_run"] = run
                mask |= _SLOT_OUTCOME_CHECKPOINT

        if (
            not (mask & _SLOT_REPLAN_ACK)
            and "autonomous_replan_ack" in run
            and autonomous_replan_ack_recorded(run)
        ):
            context["latest_autonomous_replan_ack_run"] = run
            mask |= _SLOT_REPLAN_ACK

        if not (mask & _SLOT_REPLAN_FEEDBACK) and isinstance(
            run.get("replan_ack_feedback"), dict
        ):
            context["latest_replan_ack_feedback_run"] = run
            mask |= _SLOT_REPLAN_FEEDBACK

        if not (mask & _SLOT_MATERIAL_MILESTONE):
            raw_outcome = run.get("delivery_outcome")
            if raw_outcome is not None:
                outcome_text = (
                    raw_outcome.strip()
                    if isinstance(raw_outcome, str)
                    else str(raw_outcome or "").strip()
                )
                if outcome_text in MATERIAL_DELIVERY_OUTCOMES:
                    if run.get("replan_obligation_id"):
                        milestone_candidates.setdefault(agent_id, []).append((index, run))
                    else:
                        pending = milestone_candidates.get(agent_id)
                        if pending is not None:
                            pending.append((index, run))
                        else:
                            context["latest_material_milestone_run"] = run
                        mask |= _SLOT_MATERIAL_MILESTONE

        if (
            not (mask & _SLOT_EVIDENCE_DELIVERY)
            and "progress_observation" in run
            and _is_evidence_delivery_run(run)
        ):
            context["latest_evidence_delivery_run"] = run
            mask |= _SLOT_EVIDENCE_DELIVERY

        agent_masks[agent_id] = mask

    accepted_blocked_replans, active_turn_retries = _qualify_minimal_semantic_candidates(
        runs,
        retry_candidates=retry_candidates,
        outcome_candidates=outcome_candidates,
        milestone_candidates=milestone_candidates,
        observed_at=observed_at,
    )
    active_blocked_retry_runs = [
        run for index, run in retry_candidates if index in active_turn_retries
    ]
    _resolve_replan_filtered_slot(
        contexts,
        outcome_candidates,
        field="latest_outcome_vision_checkpoint_run",
        accepted_blocked_replans=accepted_blocked_replans,
    )
    _resolve_replan_filtered_slot(
        contexts,
        milestone_candidates,
        field="latest_material_milestone_run",
        accepted_blocked_replans=accepted_blocked_replans,
    )

    semantic_history: dict[str, Any] = {
        "schema_version": GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION,
        "active_blocked_retry_runs": active_blocked_retry_runs,
        "agents": [
            context
            for context in contexts.values()
            if any(field in context for field in SEMANTIC_CONTEXT_RUN_FIELDS)
            or "vision_retired_at" in context
        ],
    }
    if latest_owner_correction_run is not None:
        semantic_history["latest_owner_correction_run"] = latest_owner_correction_run
    return semantic_history


def iter_goal_semantic_history_runs(value: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Enumerate retained Run references without reselecting or limiting history.

    The filesystem adapter uses this shape-owned traversal to observe artifacts
    after semantic reduction, including evidence outside the recent-run window.
    """
    for context in value.get("agents", []):
        for field in SEMANTIC_CONTEXT_RUN_FIELDS:
            run = context.get(field)
            if isinstance(run, dict):
                yield run
    yield from value.get("active_blocked_retry_runs", [])
    correction = value.get("latest_owner_correction_run")
    if isinstance(correction, dict):
        yield correction


def compact_goal_semantic_history(
    value: Any,
    *,
    compact_run: RunCompactor,
) -> dict[str, Any] | None:
    """Compact selected semantic runs through the canonical run compactor."""

    if not isinstance(value, dict):
        return None
    agents: list[dict[str, Any]] = []
    for raw_context in value.get("agents") or []:
        if not isinstance(raw_context, dict):
            continue
        agent_id = str(raw_context.get("agent_id") or "").strip()
        if not agent_id:
            continue
        context: dict[str, Any] = {"agent_id": agent_id}
        retired_at = str(raw_context.get("vision_retired_at") or "").strip()
        if retired_at:
            context["vision_retired_at"] = retired_at
        for field in SEMANTIC_CONTEXT_RUN_FIELDS:
            run = raw_context.get(field)
            if isinstance(run, dict):
                compacted_run = compact_run(run)
                context[field] = {
                    key: compacted_run[key]
                    for key in SEMANTIC_CONTEXT_RUN_PAYLOAD_FIELDS[field]
                    if key in compacted_run
                }
        if len(context) > 1:
            agents.append(context)

    compact: dict[str, Any] = {
        "schema_version": GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION,
        "agents": agents,
    }
    compact["active_blocked_retry_runs"] = [
        compact_run(run)
        for run in value.get("active_blocked_retry_runs") or []
        if isinstance(run, dict)
    ]
    owner_correction_run = value.get("latest_owner_correction_run")
    if isinstance(owner_correction_run, dict):
        compacted_run = compact_run(owner_correction_run)
        compact["latest_owner_correction_run"] = {
            key: compacted_run[key]
            for key in OWNER_CORRECTION_RUN_PAYLOAD_FIELDS
            if key in compacted_run
        }
    return compact if agents or "latest_owner_correction_run" in compact else None


def latest_runs_with_agent_context(
    runs: list[dict[str, Any]],
    *,
    limit: int,
    agent_lane_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return a strict recent-run drill-down window.

    Durable control semantics live in ``goal_semantic_history_v0`` instead of
    expanding this display list beyond its advertised limit.

    ``agent_lane_id`` adds one lane-scoped decision window next to the
    goal-wide display window. Agent-lane replan triggers count only that lane's
    material runs since its own last replan ACK, so a Goal with several active
    lanes can interleave more than ``limit`` peer records between two rows of a
    single lane and hide that lane's own threshold. The requesting lane keeps
    the same ``AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK`` budget of non-neutral
    records and accepted ACK boundaries. No-op reviews and accounting rows
    cannot consume that budget before the typed history owner sees the work.
    The goal-wide display rows stay in place, including recent neutral rows.
    """

    bounded = max(0, limit)
    goal_window = list(runs[:bounded])
    if not agent_lane_id:
        return goal_window
    lane_present = False
    lane_positions: list[int] = []
    for position, run in enumerate(runs):
        attributed = run_history_agent_id(run)
        if attributed == agent_lane_id:
            lane_present = True
        elif attributed is not None:
            continue
        if len(lane_positions) < AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK:
            if (str(run.get("classification") or "").strip()
                    in REPLAN_HISTORY_NEUTRAL_CLASSIFICATIONS
                    and not autonomous_replan_ack_recorded(run)):
                continue
            lane_positions.append(position)
        if lane_present and len(lane_positions) >= AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK:
            break
    if not lane_present:
        return goal_window
    return [
        runs[position]
        for position in sorted(
            {
                *range(min(bounded, len(runs))),
                *lane_positions[:AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK],
            }
        )
    ]

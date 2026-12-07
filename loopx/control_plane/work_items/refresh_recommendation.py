from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..agents.agent_lane_recommendation import build_agent_lane_next_action
from ..coordination.local_authority import read_canonical_todos_if_promoted
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..todos.contract import normalize_todo_id
from ...feedback import validate_local_control_text
from ...state_projection import active_state_next_action_entries
from ..todos.resume_condition import TodoResumeRolloutEvents

REFRESH_RECOMMENDATION_REQUEST_SCHEMA_VERSION = "refresh_recommendation_request_v0"
REFRESH_RECOMMENDATION_SCHEMA_VERSION = "refresh_recommendation_v0"
DEFAULT_REFRESH_ACTION = (
    "inspect refreshed active goal state and continue the next bounded progress segment"
)
RECOMMENDED_ACTION_SOURCE_EXPLICIT = "explicit_arg"
RECOMMENDED_ACTION_SOURCE_SETTLEMENT_BOUND_TODO = "settlement_bound_todo"
RECOMMENDED_ACTION_SOURCE_AGENT_LANE_SELECTED_TODO = "agent_lane_selected_todo"
RECOMMENDED_ACTION_SOURCE_ACTIVE_NEXT_ACTION = "active_state_next_action"
RECOMMENDED_ACTION_SOURCE_AGENT_TODO_FALLBACK = "agent_todo_fallback"
RECOMMENDED_ACTION_SOURCE_DEFAULT = "default_refresh_action"


@dataclass(frozen=True)
class RefreshPlanningSource:
    state_text: str
    events: list[dict[str, object]]
    todo_fields: dict[str, object]
    canonical_snapshot: dict[str, object]


def load_refresh_planning_source(
    runtime_root: Path,
    goal_id: str,
    state_path: Path,
    *,
    require_display: bool,
    registry_path: Path | None = None,
    state_text: str | None = None,
    oracle_registry_is_source: bool = False,
    registry: Mapping[str, object] | None = None,
) -> RefreshPlanningSource:
    """Read one shared planning snapshot without repairing its display.

    Canonical Todos remain available without a Markdown display; steps bind to
    that task snapshot. Provider failures propagate rather than using prose.
    """
    events = TodoResumeRolloutEvents([], runtime_root=runtime_root, goal_id=goal_id)
    canonical = dict(
        read_canonical_todos_if_promoted(
            runtime_root=runtime_root,
            goal_id=goal_id,
            include_summary=True,
            rollout_events=events,
        )
    )
    from ..todos.goal_todo_projection import observe_todo_acceptance
    oracle_registry = registry_path
    if (
        canonical.get("goal_acceptance_oracle_observation_basis") is not None
        and oracle_registry is not None
        and not oracle_registry_is_source
    ):
        from .recommendation_source_io import load_recommendation_source_goal
        # A shared roster's checkout is display data, including on refresh
        # paths without --next-action. Observe the current source workspace.
        oracle_registry, _ = load_recommendation_source_goal(
            oracle_registry,
            goal_id,
            registry=registry,
        )
    raw_todo_fields = canonical["_todo_fields"]
    fields = dict(
        observe_todo_acceptance(
            dict(raw_todo_fields) if isinstance(raw_todo_fields, Mapping) else {},
            canonical,
            registry_path=oracle_registry,
            goal_id=goal_id,
        )
    )
    if state_text is not None:
        text = state_text
    else:
        try:
            text = state_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            if require_display:
                raise FileNotFoundError(f"state file does not exist: {state_path}") from None
            text = ""
    return RefreshPlanningSource(text, events, fields, canonical)


def _first_valid_action(values: list[str]) -> str | None:
    for value in values:
        try:
            validate_local_control_text("derived recommended_action", value)
        except ValueError:
            continue
        return value
    return None


def _exact_todo(
    summary: Mapping[str, object] | None,
    todo_id: str | None,
) -> dict[str, object] | None:
    normalized = normalize_todo_id(todo_id)
    if not normalized or not isinstance(summary, Mapping):
        return None
    items = summary.get("items")
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, Mapping):
            continue
        if normalize_todo_id(item.get("todo_id")) != normalized:
            continue
        exact = dict(item)
        exact["selection_binding"] = "heartbeat_receipt"
        return exact
    return None


def _first_executable_todo(
    summary: Mapping[str, object] | None,
) -> dict[str, object] | None:
    if not isinstance(summary, Mapping):
        return None
    items = summary.get("first_executable_items")
    for item in items if isinstance(items, list) else []:
        if isinstance(item, Mapping):
            return dict(item)
    return None


def resolve_refresh_recommendation(
    state_text: str,
    *,
    explicit_action: str | None = None,
    agent_id: str | None = None,
    settlement_identity: Mapping[str, object] | None = None,
    registry_goal: Mapping[str, object] | None = None,
    state_path: Path | None = None,
    rollout_events: list[dict[str, object]] | None = None,
    todo_fields: Mapping[str, object] | None = None,
    next_step: str | None = None,
    next_step_basis: str | None = None,
    admitted_next_step_basis: str | None = None,
    source_context: Mapping[str, object] | None = None,
    runs: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    """Adapt canonical Todo facts into the TS-owned refresh read reducer."""

    settlement_todo_id: str | None = None
    next_action_entries: list[str] = []
    shared_action: str | None = None
    summary: dict[str, object] | None = None
    lane_candidate: dict[str, object] | None = None
    if not explicit_action or next_step:
        raw_todo_id = (
            settlement_identity.get("todo_id")
            if isinstance(settlement_identity, Mapping)
            else None
        )
        settlement_todo_id = normalize_todo_id(
            raw_todo_id if isinstance(raw_todo_id, str) else None
        )
        next_action_entries = active_state_next_action_entries(
            state_text,
            limit=None,
            text_limit=500,
        )
        shared_action = _first_valid_action(next_action_entries)
        observed = todo_fields.get("agent_todos") if todo_fields is not None else None
        summary = dict(observed) if isinstance(observed, Mapping) else None
        lane_candidate = build_agent_lane_next_action(
            agent_identity={"agent_id": agent_id} if agent_id else None,
            agent_todo_summary=summary,
            capability_gate=None,
            active_next_action=next_action_entries,
            receipt_bound_todo_id=settlement_todo_id,
        )
    if next_step and not agent_id:
        raise ValueError("--next-action requires a registered --agent-id")
    if next_step and explicit_action and next_step != explicit_action:
        raise ValueError("--next-action and --recommended-action must agree when supplied together")
    try:
        result = effect_runtime_result(
            "work_item.refresh_recommendation.resolve",
            {
                "schema_version": REFRESH_RECOMMENDATION_REQUEST_SCHEMA_VERSION,
                # A step decorates the selected task; its text must not bypass
                # task selection via the unbound explicit recommendation arm.
                "explicit_action": None if next_step else explicit_action,
                "agent_id": agent_id,
                "settlement_identity": (
                    dict(settlement_identity)
                    if settlement_todo_id and isinstance(settlement_identity, Mapping)
                    else None
                ),
                "settlement_candidate": _exact_todo(summary, settlement_todo_id),
                "agent_lane_candidate": lane_candidate,
                "active_state_next_action": shared_action,
                "unscoped_agent_todo_fallback": _first_executable_todo(summary),
                "default_action": DEFAULT_REFRESH_ACTION,
            },
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, Mapping) or (
        result.get("schema_version") != REFRESH_RECOMMENDATION_SCHEMA_VERSION
    ):
        raise RuntimeError("TypeScript refresh recommendation shape mismatch")
    resolved = dict(result)
    if source_context is not None and agent_id and summary is not None:
        from .recommendation_source_io import lane_recommendation_context, latest_bound_recommendation
        raw_resolved_todo = resolved.get("todo_id")
        task = _exact_todo(
            summary,
            str(raw_resolved_todo) if isinstance(raw_resolved_todo, str) else None,
        )
        selected = lane_candidate
        if resolved.get("recommended_action_source") == RECOMMENDED_ACTION_SOURCE_SETTLEMENT_BOUND_TODO:
            selected = task
        context = lane_recommendation_context(
            source_context,
            agent_id=agent_id,
            selected_todo=selected,
            task=task,
            prior_resolution=latest_bound_recommendation(runs or [], agent_id),
            settlement_identity=settlement_identity,
            write={"text": next_step, "expected_basis": next_step_basis,
                   "admitted_basis": admitted_next_step_basis} if next_step else None,
        )
        if next_step:
            raw_resolution = context.get("resolution")
            if isinstance(raw_resolution, Mapping):
                resolved = dict(raw_resolution)
        else:
            raw_selected = context.get("selected_todo")
            if isinstance(raw_selected, Mapping) and raw_selected.get("next_step"):
                # A derived refresh may reuse the bound step but never mint a new
                # step receipt or silently change its original read basis.
                resolved = {**resolved, "recommended_action": raw_selected["next_step"]}
    validate_local_control_text(
        "recommended_action",
        str(resolved.get("recommended_action") or ""),
    )
    return resolved


def derive_recommended_action_with_source(
    state_text: str,
    *,
    agent_id: str | None = None,
) -> tuple[str, str]:
    resolved = resolve_refresh_recommendation(state_text, agent_id=agent_id)
    return (
        str(resolved["recommended_action"]),
        str(resolved["recommended_action_source"]),
    )


def derive_recommended_action(state_text: str) -> str:
    return derive_recommended_action_with_source(state_text)[0]

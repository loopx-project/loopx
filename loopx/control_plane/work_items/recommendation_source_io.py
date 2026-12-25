"""Source I/O for the existing TS recommendation owner; no task write authority."""
from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Required, TypedDict, cast

from ...agent_registry import load_goal_from_registry, registered_agent_ids_for_goal
from ...feedback import validate_local_control_text
from ...file_lock import exclusive_cross_runtime_file_lock
from ...history import load_index_snapshot, load_registry
from ...registry import registry_goals
from ...state_projection import active_state_next_action_entries
from ..agents.agent_lane_recommendation import build_agent_lane_next_action
from ..coordination.local_authority import read_canonical_todos_if_promoted
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..runtime.local_state_write_correctness import stable_write_digest
from ..runtime.run_index_source import RunIndexSourceRevision, run_index_source_revision
from ..runtime.runtime_projection_route import resolve_goal_source_runtime_route
from ..runtime.time import chronology_key
from ..todos.contract import normalize_todo_id
from ..todos.frontier_revision import FRONTIER_REVISION_FIELDS
from ..todos.projection_document import TodoProjectionDocument
from ..todos.resume_condition import TodoResumeRolloutEvents

from .refresh_cli_constants import DEFAULT_REFRESH_ACTION as DEFAULT_REFRESH_ACTION
from .work_item_regular_file_io import read_regular_file_text

_MAX_RECOMMENDATION_STATE_BYTES = 16 * 1024 * 1024

REFRESH_RECOMMENDATION_REQUEST_SCHEMA_VERSION = "refresh_recommendation_request_v0"
REFRESH_RECOMMENDATION_SCHEMA_VERSION = "refresh_recommendation_v0"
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
    staged_successor_id: str | None = None


class LaneRecommendationContext(TypedDict, total=False):
    basis: Required[str]
    admitted: bool
    selected_todo: dict[str, object] | None
    resolution: dict[str, object]
    error: str
    error_code: str


class RecommendationWritebackRejected(ValueError):
    def __init__(self, result: Mapping[str, object]) -> None:
        super().__init__(str(result["error"]))
        self.code = result["error_code"]
        self.payload: dict[str, object] = {"recommendation_writeback": dict(result)}


def load_recommendation_source_goal(
    registry_path: Path,
    goal_id: str,
    *,
    registry: Mapping[str, object] | None = None,
    runtime_root: Path | None = None,
) -> tuple[Path, dict[str, object] | None]:
    invoked_registry = registry_path.expanduser().resolve()
    invoked_payload: dict[str, object] = (
        dict(registry) if registry is not None else dict(load_registry(invoked_registry))
    )
    route = resolve_goal_source_runtime_route(
        registry_path=invoked_registry,
        goal_id=goal_id,
        registry=invoked_payload,
        undeclared_runtime_root=runtime_root,
    )
    source_registry = Path(str(route["source_registry"])).resolve()
    if source_registry == invoked_registry:
        matching = next(
            (
                dict(goal)
                for goal in registry_goals(invoked_payload)
                if isinstance(goal, Mapping) and str(goal.get("id")) == str(goal_id)
            ),
            None,
        )
        return source_registry, matching
    loaded = load_goal_from_registry(source_registry, goal_id)
    return source_registry, dict(loaded) if loaded is not None else None


def recommendation_source_context(
    goal: Mapping[str, object],
    state_text: str,
    *,
    source_registry: Path | None,
    todo_fields: Mapping[str, object] | None = None,
) -> dict[str, object]:
    # This is a source-facts read fence, never a canonical Goal intent revision.
    # Todo regions and compatibility Next Action are not independent intent.
    if not state_text and todo_fields is not None:
        from ..todos.projection_document import recovered_todo_projection_skeleton
        # Read the same degraded display the canonical projection owner will
        # deliver. Repairing a missing display is not an intent/step transition.
        state_text = recovered_todo_projection_skeleton(str(goal["id"]))
    narrative = TodoProjectionDocument.parse(state_text).narrative
    lines = narrative.splitlines()
    preserved: list[str] = []
    in_next_action = False
    for line in lines:
        if line.startswith("## "):
            in_next_action = line.strip() == "## Next Action"
        if not in_next_action and not line.startswith("updated_at:"):
            preserved.append(line)
    raw_agent_todos = (todo_fields or {}).get("agent_todos")
    agent_todos = dict(raw_agent_todos) if isinstance(raw_agent_todos, Mapping) else {}
    return {
        "goal_id": goal["id"],
        "registered_agents": registered_agent_ids_for_goal(dict(goal)),
        "source_revision": "sha256:" + stable_write_digest({
            "source_registry": str(source_registry.resolve()) if source_registry else None,
            "goal": {
                key: goal.get(key)
                for key in ("id", "goal_instance_id", "status", "repo", "state_file", "authority_sources")
            },
            "narrative": "\n".join(preserved).strip(),
            "acceptance_contract": agent_todos.get("goal_acceptance_contract"),
        }),
    }


@dataclass(frozen=True, slots=True)
class RecommendationHistory:
    """Latest lane receipts from this status request's complete, strict index."""

    path: Path
    revision: RunIndexSourceRevision
    digest: str
    steps: list[dict[str, object]]

    def current(self, path: Path) -> bool:
        if path != self.path or run_index_source_revision(path) != self.revision:
            return False
        # Recheck the bytes at the original read point, including same-size
        # rewrites. A missing journal must still follow the normal empty read.
        try:
            with path.open("rb") as stream:
                digest = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
            return digest == self.digest and run_index_source_revision(path) == self.revision
        except FileNotFoundError:
            return False


def recommendation_runs(
    runtime_root: Path, goal_id: str, *, retained: RecommendationHistory | None = None,
) -> list[dict[str, object]]:
    path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    # Only the status projection supplies retained steps. Other callers
    # still request all recommendation records, including superseded ones.
    if retained is not None and retained.current(path):
        return retained.steps
    # Resolve overlays across the entire journal before filtering. Decisions
    # bind to recorded paths, independent of current artifact availability.
    rows = load_index_snapshot(path, include_artifact_status=False).records
    # Stable sort in reverse source order keeps the later run first on ties.
    return sorted(
        (row for row in reversed(rows) if "recommended_action_resolution" in row),
        key=lambda row: chronology_key(row.get("generated_at")),
        reverse=True,
    )


def recommendation_run_decision(row: Mapping[str, object]) -> dict[str, object] | None:
    # Journal decoding only. The TS owner validates source, actor and task binding.
    resolution = row.get("recommended_action_resolution")
    if not isinstance(resolution, Mapping):
        return None
    if resolution.get("recommended_action_source") == RECOMMENDED_ACTION_SOURCE_EXPLICIT:
        # Preserve the same committed decision identity in full and retained
        # history. A derived observation does not retire or mint a step.
        return {
            **dict(resolution),
            "agent_id": row.get("agent_id"),
            "goal_id": row.get("goal_id"),
            "journal_source": {key: row.get(key) for key in ("generated_at", "json_path")},
        }
    return dict(resolution) if resolution.get("step_revision") else None


def latest_bound_recommendation(
    runs: list[dict[str, object]],
    agent_id: str,
) -> dict[str, object] | None:
    for row in runs:
        if row.get("agent_id") == agent_id:
            decision = recommendation_run_decision(row)
            if decision is not None:
                return decision
    return None


def lane_recommendation_context(
    source: Mapping[str, object],
    *,
    agent_id: str | None,
    selected_todo: Mapping[str, object] | None,
    task: Mapping[str, object] | None,
    prior_resolution: Mapping[str, object] | None = None,
    write: Mapping[str, object] | None = None,
    settlement_identity: Mapping[str, object] | None = None,
) -> LaneRecommendationContext:
    # Reuse the existing frontier's semantic fact vocabulary. Display indexes,
    # selection reasons and bounded text decorations are not task revisions.
    facts = (
        {
            key: task[key]
            for key in (*FRONTIER_REVISION_FIELDS, "updated_at", "completed_at", "goal_acceptance_guard")
            if task.get(key) is not None
        }
        if task is not None
        else None
    )
    try:
        result = effect_runtime_result("work_item.refresh_recommendation.lane", {
            **dict(source),
            "agent_id": agent_id,
            "selected_todo": dict(selected_todo) if selected_todo is not None else None,
            "task_facts": facts,
            "prior_resolution": dict(prior_resolution) if prior_resolution is not None else None,
            "write": dict(write) if write is not None else None,
            "settlement_identity": dict(settlement_identity) if settlement_identity is not None else None,
        })
    except EffectRuntimeRejected as error:
        raise ValueError(str(error)) from error
    if not isinstance(result, dict) or not isinstance(result.get("basis"), str):
        raise RuntimeError("invalid TypeScript lane recommendation result")
    if write is not None and result.get("admitted") is not True:
        raise RecommendationWritebackRejected(result)
    return cast(LaneRecommendationContext, result)


def project_agent_next_actions(
    goal: Mapping[str, object],
    todo_fields: Mapping[str, object],
    *,
    source: Mapping[str, object],
    runs: list[dict[str, object]],
) -> list[dict[str, object]]:
    raw_summary = todo_fields.get("agent_todos")
    summary = dict(raw_summary) if isinstance(raw_summary, Mapping) else {}
    raw_items = summary.get("items")
    tasks: dict[str, Mapping[str, object]] = {
        str(item["todo_id"]): item
        for item in (raw_items if isinstance(raw_items, list) else [])
        if isinstance(item, Mapping) and item.get("todo_id")
    }
    routes: list[dict[str, object]] = []
    for agent in registered_agent_ids_for_goal(dict(goal)):
        selected = build_agent_lane_next_action(
            agent_identity={"agent_id": agent},
            agent_todo_summary=summary,
            capability_gate=None,
            active_next_action=[],
        )
        if selected:
            raw_todo_id = selected.get("todo_id")
            context = lane_recommendation_context(
                source,
                agent_id=agent,
                selected_todo=selected,
                task=tasks.get(str(raw_todo_id)) if raw_todo_id is not None else None,
                prior_resolution=latest_bound_recommendation(runs, agent),
            )
            raw_route = context.get("selected_todo")
            route = dict(raw_route) if isinstance(raw_route, Mapping) else {}
            routes.append({
                key: route[key]
                for key in ("agent_id", "todo_id", "text", "next_step", "next_action_basis")
                if key in route
            })
    return routes


@contextmanager
def recommendation_source_guard(
    registry_path: Path,
    state_path: Path,
    goal_id: str,
    *,
    source_registry: Path,
) -> Iterator[tuple[dict[str, object] | None, str]]:
    # Registration/configuration use the same registry lock. Quota's outer
    # index/source guard precedes this short registry -> state critical section.
    # Release before projection/global sync to avoid recursive registry locking.
    # Configuration locks source before its shared projection. Keep that order,
    # and revalidate the projection's route under both locks before using it.
    with ExitStack() as stack:
        stack.enter_context(exclusive_cross_runtime_file_lock(source_registry, operation="recommendation-writeback"))
        if registry_path.resolve() != source_registry.resolve():
            stack.enter_context(exclusive_cross_runtime_file_lock(registry_path, operation="recommendation-writeback"))
        current_source, goal = load_recommendation_source_goal(registry_path, goal_id)
        if current_source != source_registry.resolve():
            raise ValueError("Next Action source registry changed; read current status and rejudge before retrying")
        stack.enter_context(exclusive_cross_runtime_file_lock(state_path, operation="recommendation-writeback"))
        state_content = read_regular_file_text(
            state_path.expanduser().resolve(),
            max_bytes=_MAX_RECOMMENDATION_STATE_BYTES,
            label="recommendation state file",
            allow_hard_links=True,
            missing_ok=True,
        )
        yield goal, "" if state_content is None else state_content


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
        loaded = read_regular_file_text(
            state_path.expanduser().resolve(),
            max_bytes=_MAX_RECOMMENDATION_STATE_BYTES,
            label="recommendation state file",
            allow_hard_links=True,
            missing_ok=True,
        )
        if loaded is None:
            if require_display:
                raise FileNotFoundError(f"state file does not exist: {state_path}") from None
            text = ""
        else:
            text = loaded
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
            write={
                "text": next_step,
                "expected_basis": next_step_basis,
                "admitted_basis": admitted_next_step_basis,
            }
            if next_step
            else None,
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

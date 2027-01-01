from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Callable, Optional

from ...boundary_authority import checkpointed_boundary_authority_display_summary
from ...orchestration import compact_orchestration_policy
from ..presentation.goal_metadata import goal_parent_fields
from ..work_items.lifecycle import lifecycle_history_scope
from .run_context_retention import (
    compact_goal_semantic_history,
    latest_runs_with_agent_context,
)


LatestRun = Callable[[dict[str, Any]], Optional[dict[str, Any]]]
GoalLifecycleFields = Callable[[dict[str, Any], Optional[dict[str, Any]]], dict[str, Any]]
GoalProjection = Callable[[dict[str, Any]], Optional[dict[str, Any]]]
RunCompactor = Callable[[dict[str, Any]], dict[str, Any]]
QuotaStatus = Callable[[dict[str, Any]], dict[str, Any]]
StatusNeutralRun = Callable[[dict[str, Any]], bool]


def goal_status_row(payload: Mapping[str, object], goal_id: str) -> Mapping[str, object] | None:
    """Index and membership must come from one unambiguous observation."""
    history = payload.get("run_history")
    goals = history.get("goals") if isinstance(history, Mapping) else None
    if not isinstance(goals, list):
        return None
    rows = [row for row in goals if isinstance(row, Mapping) and row.get("id") == goal_id]
    return rows[0] if len(rows) == 1 else None


def status_agent_generations(row: Mapping[str, object]) -> dict[str, int] | None:
    """Absent counters predate the first removal. Never treat malformed data as generation zero."""
    observed = row.get("registry_agent_generations", {})
    if not isinstance(observed, dict) or any(type(n) is not int or n < 1 for n in observed.values()):
        return None
    return observed


def latest_run(
    goal: dict[str, Any],
    *,
    is_status_neutral_run: StatusNeutralRun,
) -> dict[str, Any] | None:
    status_run = goal.get("latest_status_run")
    if isinstance(status_run, dict) and not is_status_neutral_run(status_run):
        return status_run

    runs = goal.get("latest_runs")
    if not isinstance(runs, list) or not runs:
        return None
    for run in runs:
        if not isinstance(run, dict):
            continue
        if is_status_neutral_run(run):
            continue
        return run
    return None


def compact_goal_coordination(coordination: Any) -> dict[str, Any] | None:
    if not isinstance(coordination, dict):
        return None
    compact = dict(coordination)
    authority_summary = checkpointed_boundary_authority_display_summary(coordination)
    if authority_summary is not None:
        compact["checkpointed_boundary_authority"] = authority_summary
    elif "checkpointed_boundary_authority" in compact:
        compact.pop("checkpointed_boundary_authority", None)
    return compact


@lifecycle_history_scope()
def build_run_history(
    history: dict[str, Any],
    *,
    latest_run: LatestRun,
    goal_lifecycle_fields: GoalLifecycleFields,
    subagent_activity_for_goal: GoalProjection,
    compact_run: RunCompactor,
    compact_runs: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    quota_status: QuotaStatus,
    display_limit: int | None = None,
    recent_run_limit: int | None = None,
    include_goal_subagent_configuration: bool = False,
    agent_lane_id: str | None = None,
) -> dict[str, Any]:
    display_limit = None if display_limit is None else max(0, display_limit)

    def project(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return compact_runs(runs) if compact_runs is not None else [compact_run(run) for run in runs]

    goals: list[dict[str, Any]] = []
    for goal in history.get("goals") or []:
        if not isinstance(goal, dict):
            continue
        current_run = latest_run(goal)
        lifecycle_fields = goal_lifecycle_fields(goal, current_run)
        subagent_activity = subagent_activity_for_goal(goal)
        retained = [run for run in goal.get("latest_runs") or [] if isinstance(run, dict)]
        if display_limit is not None:
            retained = latest_runs_with_agent_context(
                retained, limit=display_limit, agent_lane_id=agent_lane_id,
            )
        latest_runs = project([*retained, current_run] if current_run else retained)
        current_summary = latest_runs.pop() if current_run else None
        semantic_history = compact_goal_semantic_history(
            goal.get("semantic_history"),
            compact_run=compact_run,
        )
        goals.append(
            {
                "id": goal.get("id"),
                **goal_parent_fields(goal),
                "activation_state": goal.get("activation_state") or "active",
                "registry_goal_digest": goal.get("registry_goal_digest"),
                **({"registry_agent_generations": goal["registry_agent_generations"]}
                   if "registry_agent_generations" in goal else {}),
                "host_worker_observations": goal.get("host_worker_observations"),
                "display_name": goal.get("display_name"),
                "goal_objective": goal.get("goal_objective"),
                "domain": goal.get("domain"),
                "status": goal.get("status"),
                "lifecycle_phase": lifecycle_fields["lifecycle_phase"],
                "lifecycle_flags": lifecycle_fields["lifecycle_flags"],
                "registry_member": goal.get("registry_member"),
                "legacy_runtime_goal": goal.get("legacy_runtime_goal"),
                "adapter_kind": goal.get("adapter_kind"),
                "adapter_status": goal.get("adapter_status"),
                "coordination": compact_goal_coordination(goal.get("coordination")),
                "explore_graph": goal.get("explore_graph")
                if isinstance(goal.get("explore_graph"), dict)
                else None,
                "guards": goal.get("guards") if isinstance(goal.get("guards"), list) else [],
                "next_probe": goal.get("next_probe"),
                "authority_registry": goal.get("authority_registry"),
                "quota": quota_status(goal) if goal.get("registry_member") else None,
                "index_digest": goal.get("index_digest"),
                "index_exists": goal.get("index_exists"),
                "raw_index_records": goal.get("raw_index_records"),
                "unique_runs": goal.get("unique_runs"),
                "subagent_activity": subagent_activity,
                "latest_status_run": current_summary,
                "latest_runs": latest_runs,
            }
        )
        if include_goal_subagent_configuration:
            goals[-1]["spawn_policy"] = (
                compact_orchestration_policy(goal.get("spawn_policy"))
                if isinstance(goal.get("spawn_policy"), dict)
                else None
            )
        if semantic_history is not None:
            goals[-1]["semantic_history"] = semantic_history

    recent = [run for run in history.get("runs") or [] if isinstance(run, dict)]
    recent_limit = recent_run_limit if recent_run_limit is not None else display_limit
    if recent_limit is not None:
        recent = recent[: max(0, recent_limit)]
    recent_runs = project(recent)
    return {
        "available": True,
        "goal_count": history.get("goal_count"),
        "run_count": history.get("run_count"),
        "goals": goals,
        "recent_runs": recent_runs,
    }

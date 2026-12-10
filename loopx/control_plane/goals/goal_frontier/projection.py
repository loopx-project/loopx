"""Thin Python adapter for TS-owned goal_frontier projection and vision-audit builders."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal, cast, overload

from ...effect_runtime import effect_runtime_result
from ...todos.resume_planning import read_todo_deferred_work_counts

Payload = dict[str, object]
PayloadView = Mapping[str, object]

GOAL_FRONTIER_PROJECTION_SCHEMA_VERSION = "goal_frontier_projection_v0"
VISION_CONTINUATION_AUDIT_SCHEMA_VERSION = "vision_continuation_audit_v0"
VISION_GAP_JUDGE_SCHEMA_VERSION = "vision_gap_judge_v0"
AUTONOMOUS_REPLAN_DECISION_SCHEMA_VERSION = "autonomous_replan_decision_v0"
AUTONOMOUS_REPLAN_REQUIRED_MODE = "autonomous_replan_required"


class GoalFrontierProjectionContext(dict[str, object]):
    """Typed goal-frontier context keeping ``dict`` compatibility for callers."""

    @overload
    def __getitem__(self, key: Literal["schema_version"]) -> str: ...
    @overload
    def __getitem__(self, key: str) -> object: ...
    def __getitem__(self, key: str) -> object:
        return super().__getitem__(key)

    @overload
    def get(
        self,
        key: Literal[
            "replan_obligation", "vision_wait_state", "latest_replan_ack",
            "projected_replan_ack", "replan_transition_ack", "run_replan_transition_ack",
        ],
        default: object = None,
        /,
    ) -> Payload | None: ...
    @overload
    def get(self, key: Literal["replan_scope", "goal_frontier_projection"], default: object = None, /) -> Payload: ...
    @overload
    def get(
        self, key: Literal["acceptance_gaps", "replan_transition_candidates"], default: object = None, /,
    ) -> list[Payload]: ...
    @overload
    def get(self, key: str, default: object = None, /) -> object: ...
    def get(self, key: str, default: object = None, /) -> object:
        return super().get(key, default)


def _project(op: str, **params: object) -> object:
    return effect_runtime_result("goal.frontier_projection.project", {"op": op, **params})


def _as_dict_list(items: Sequence[PayloadView] | None) -> list[Payload]:
    return [dict(item) for item in (items or ()) if isinstance(item, Mapping)]


def safe_non_negative_int(value: object) -> int:
    if not value or not isinstance(value, (int, float, str, bytes, bytearray)):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def autonomous_replan_is_required(replan_obligation: PayloadView | None) -> bool:
    return bool(replan_obligation and replan_obligation.get("required"))


def _deferred_successors(summary: Payload | None, *, agent_id: str | None) -> Payload:
    source = summary if isinstance(summary, dict) else {}
    counts = read_todo_deferred_work_counts(source)
    raw_candidates = source.get("deferred_resume_candidates")
    candidates = [
        item
        for item in (
            raw_candidates
            if isinstance(raw_candidates, Sequence) and not isinstance(raw_candidates, (str, bytes, bytearray))
            else ()
        )
        if isinstance(item, dict)
    ]
    ready_todo_ids = [
        tid for item in candidates[:5] if (tid := str(item.get("todo_id") or "").strip())
    ]
    raw_ready_by_agent = counts.get("ready_by_agent")
    ready_by_agent = raw_ready_by_agent if isinstance(raw_ready_by_agent, dict) else {}
    projection: Payload = {
        "ready_count": counts["ready"],
        "blocked_count": counts["blocked"],
        "unknown_count": counts["unknown"],
        "counts_complete": counts["complete"],
        "current_agent_ready_count": ready_by_agent.get(agent_id, 0) if agent_id else 0,
        "ready_todo_ids": ready_todo_ids,
    }
    if ready_todo_ids:
        projection["top_ready_todo_id"] = ready_todo_ids[0]
    return projection


def build_vision_gap_judge(
    *, goal_id: str | None = None, agent_id: str | None, acceptance_gaps: Sequence[PayloadView] | None,
) -> Payload:
    return cast(
        Payload,
        _project("vision_gap_judge", goal_id=goal_id, agent_id=agent_id, acceptance_gaps=_as_dict_list(acceptance_gaps)),
    )


def build_vision_continuation_audit(
    *, goal_id: str | None = None, agent_id: str | None, acceptance_gaps: Sequence[PayloadView] | None,
) -> Payload | None:
    return cast(
        Payload | None,
        _project(
            "vision_continuation_audit",
            goal_id=goal_id,
            agent_id=agent_id,
            acceptance_gaps=_as_dict_list(acceptance_gaps),
        ),
    )


def compact_replan_obligation(replan_obligation: PayloadView) -> Payload:
    return cast(Payload, _project("compact_replan_obligation", replan_obligation=dict(replan_obligation)))


def build_autonomous_replan_recommendation(
    replan_obligation: PayloadView, *, reason: str | None = None,
) -> Payload:
    return cast(
        Payload,
        _project("autonomous_replan_recommendation", replan_obligation=dict(replan_obligation), reason=reason),
    )


def build_autonomous_replan_decision(replan_obligation: PayloadView) -> Payload:
    return cast(Payload, _project("autonomous_replan_decision", replan_obligation=dict(replan_obligation)))


def build_goal_frontier_projection(
    *,
    goal_id: str,
    agent_id: str | None,
    user_counts: Mapping[str, int],
    agent_counts: Mapping[str, int],
    current_agent_claimed_advancement_count: int,
    unclaimed_advancement_count: int,
    other_agent_claimed_advancement_count: int,
    monitor_only_lane: bool,
    replan_obligation: PayloadView | None,
    acceptance_gaps: Sequence[PayloadView] | None = None,
    deferred_successors: PayloadView | None = None,
    vision_wait_state: PayloadView | None = None,
    fallback_gaps: Sequence[PayloadView] | None = None,
    todo_backlog_hygiene: PayloadView | None = None,
) -> Payload:
    projection = cast(
        Payload,
        _project(
            "goal_frontier_projection",
            goal_id=goal_id,
            agent_id=agent_id,
            user_counts=dict(user_counts),
            agent_counts=dict(agent_counts),
            current_agent_claimed_advancement_count=current_agent_claimed_advancement_count,
            unclaimed_advancement_count=unclaimed_advancement_count,
            other_agent_claimed_advancement_count=other_agent_claimed_advancement_count,
            monitor_only_lane=monitor_only_lane,
            replan_obligation=dict(replan_obligation) if isinstance(replan_obligation, Mapping) else None,
            acceptance_gaps=_as_dict_list(acceptance_gaps),
            deferred_successors=dict(deferred_successors) if isinstance(deferred_successors, Mapping) else None,
            vision_wait_state=dict(vision_wait_state) if isinstance(vision_wait_state, Mapping) else None,
            fallback_gaps=_as_dict_list(fallback_gaps),
            todo_backlog_hygiene=dict(todo_backlog_hygiene) if isinstance(todo_backlog_hygiene, Mapping) else None,
        ),
    )
    # Preserve exact Python int precision beyond IEEE-754 Number.MAX_SAFE_INTEGER.
    projection["remaining_advancement_frontier"] = {
        "current_agent_claimed_advancement_count": current_agent_claimed_advancement_count,
        "unclaimed_advancement_count": unclaimed_advancement_count,
        "other_agent_claimed_advancement_count": other_agent_claimed_advancement_count,
    }
    return projection

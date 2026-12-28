"""Host summary inputs for the TypeScript frontier read model."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal, overload

from ...agents.agent_scope_frontier import agent_scope_item_claimed_by_agent_or_unclaimed
from ...todos.resume_planning import read_todo_deferred_work_counts
from ...todos.user_gate import open_todo_count

Payload = dict[str, object]
PayloadView = Mapping[str, object]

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


def frontier_user_open_count(summary: Payload | None) -> int:
    """Keep actionable work on the frontier while passive reports await reading."""
    count = open_todo_count(summary)
    if not count or not isinstance(summary, dict):
        return count
    field = "periodic_report_review_open_count"
    if field in summary:
        passive = summary[field]
        return count - passive if type(passive) is int and 0 <= passive <= count else count

    # Older projections may omit the count. Only replay a complete action list,
    # using the same typed Quota binding check as the full, unpaged source.
    actions = summary.get("user_action_items")
    if (summary.get("gate_open_items") != [] or not isinstance(actions, list)
            or len(actions) != count or not all(isinstance(row, dict) for row in actions)
            or not any(row.get("capability_binding_ref") for row in actions)):
        return count
    from ...todos.quota_selection import project_quota_planning
    from ...todos.todo_item_semantics import todo_item_is_actionable_open

    if not all(todo_item_is_actionable_open(row) for row in actions):
        return count
    plan = project_quota_planning(
        {}, all_open_items=actions, source_open_count=count, agent_identity=None,
        filter_user_gate_blocks_agent=True, available_capabilities=None, include_source_reference=False,
    )
    return count - int(plan["lanes"].get(field, 0))


def safe_non_negative_int(value: object) -> int:
    if not value or not isinstance(value, (int, float, str, bytes, bytearray)):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def autonomous_replan_is_required(replan_obligation: PayloadView | None) -> bool:
    return replan_obligation is not None and replan_obligation.get("required") is True


def _compact_todo_id(item: object) -> str | None:
    if not isinstance(item, dict):
        return None
    text = str(item.get("todo_id") or "").strip()
    return text or None


def ready_deferred_successor_count(summary: Payload | None, *, agent_id: str | None) -> int:
    if not isinstance(summary, dict):
        return 0
    count = safe_non_negative_int(summary.get("current_agent_deferred_resume_count")) + safe_non_negative_int(
        summary.get("unclaimed_deferred_resume_count")
    )
    if count:
        return count
    return sum(agent_scope_item_claimed_by_agent_or_unclaimed(item, agent_id=agent_id)
               for item in _resume_candidates(summary))


def held_review_alternative(
    user: Payload | None, agent: Payload | None, *, agent_id: str | None,
) -> bool | None:
    """A partial preview cannot rule out work. Only positive evidence can trigger a review."""
    if open_todo_count(user) or ready_deferred_successor_count(agent, agent_id=agent_id):
        return True
    if not isinstance(user, dict) or not isinstance(agent, dict):
        return None
    # Empty queues can omit the per-agent breakdown. Never infer zero from a bounded list.
    def zero(n: object) -> bool:
        return type(n) is int and n == 0

    if zero(user.get("open_count")) and (zero(agent.get("deferred_count")) or (
        zero(agent.get("current_agent_deferred_resume_count")) and zero(agent.get("unclaimed_deferred_resume_count"))
    )):
        return False
    return None


def _resume_candidates(source: Payload) -> list[Payload]:
    rows = source.get("deferred_resume_candidates")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes, bytearray)):
        return []
    return [item for item in rows if isinstance(item, dict)]


def _deferred_successors(summary: Payload | None, *, agent_id: str | None) -> Payload:
    source = summary if isinstance(summary, dict) else {}
    counts = read_todo_deferred_work_counts(source)
    candidates = _resume_candidates(source)
    ready_todo_ids = [
        tid for item in candidates[:5] if (tid := _compact_todo_id(item))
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

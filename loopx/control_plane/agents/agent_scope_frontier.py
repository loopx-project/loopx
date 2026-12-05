from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, TypeGuard

from ..todos.contract import (
    TODO_TASK_CLASS_ADVANCEMENT,
    normalize_todo_claimed_by,
    normalize_todo_excluded_agents,
    normalize_todo_id,
)
from ..todos.handoff_gate import HandoffGateState
from ..todos.summary_item import compact_todo_summary_items
from ..todos.todo_semantics import (
    todo_item_claimed_by_agent_or_unclaimed,
    todo_item_excludes_agent,
    todo_item_is_actionable_open,
    todo_item_is_deferred,
    todo_item_task_class,
    todo_presentation_sort_key,
)


AGENT_SCOPE_FRONTIER_SCHEMA_VERSION = "agent_scope_frontier_v1"
AGENT_LANE_FRONTIER_HINT_SCHEMA_VERSION = "agent_lane_frontier_hint_v0"


class AgentScopeFrontierAction(str, Enum):
    AGENT_SCOPE_EXHAUSTED = "agent_scope_exhausted"
    AGENT_SCOPE_WAIT = "agent_scope_wait"
    REASSIGNMENT_REQUIRED = "reassignment_required"
    SUCCESSOR_REPLAN_REQUIRED = "successor_replan_required"


class AgentLaneFrontierHintDecision(str, Enum):
    CLAIM_UNOWNED_IN_SCOPE = "claim_unowned_in_scope"
    ADD_NEXT_ADVANCEMENT = "add_next_advancement"
    RECORD_NO_FOLLOWUP = "record_no_followup"
    QUIET_NOOP_BLOCKER = "quiet_noop_blocker"


def agent_scope_frontier_action(value: Any) -> AgentScopeFrontierAction | None:
    try:
        return AgentScopeFrontierAction(str(value or ""))
    except ValueError:
        return None


def read_frontier_action(payload: Mapping[str, Any]) -> str:
    """Read the canonical action, retaining the persisted v0 alias as fallback."""
    return str(payload.get("action") or payload.get("effective_action") or "")


def build_agent_scope_frontier_payload(
    *,
    agent_id: str,
    action: AgentScopeFrontierAction,
    quiet_noop_allowed: bool,
    spend_policy: str,
    reason: str,
    recommended_action: str,
    candidate_counts: dict[str, Any],
    requires_replan: bool = False,
    extra_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    reserved = {"schema_version", "action", "effective_action"}.intersection(
        extra_fields or {}
    )
    if reserved:
        raise ValueError(
            "agent-scope frontier extra_fields contain reserved keys: "
            + ", ".join(sorted(reserved))
        )
    payload: dict[str, Any] = {
        "schema_version": AGENT_SCOPE_FRONTIER_SCHEMA_VERSION,
        "agent_id": agent_id,
        "action": action.value,
        "blocks_delivery": True,
        "quiet_noop_allowed": quiet_noop_allowed,
        "spend_policy": spend_policy,
        "reason": reason,
        "recommended_action": recommended_action,
        "candidate_counts": candidate_counts,
    }
    if requires_replan:
        payload["requires_replan"] = True
    if extra_fields:
        payload.update(extra_fields)
    return payload


def _as_dict(value: object) -> dict[str, object]:
    """Return ``value`` when it is a dict, otherwise an empty dict."""
    return value if isinstance(value, dict) else {}


def _int_value(value: object) -> int:
    """Coerce numeric or string count values to int, defaulting to zero."""
    return int(value or 0) if isinstance(value, (int, float, str)) else 0


def _dict_items(value: object) -> list[dict[str, object]]:
    """Filter a list value down to dictionary items."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _first_dict(mapping: Mapping[str, object], key: str) -> dict[str, object]:
    """Return the first dictionary element stored under ``key``, or an empty dict."""
    items = _dict_items(mapping.get(key))
    return items[0] if items else {}


def _todo_identity(
    item: Mapping[str, object],
    *,
    keys: tuple[str, ...] = ("todo_id", "index", "text"),
) -> str:
    """Build a deduplication identity from the first truthy field in ``keys``."""
    for key in keys:
        if value := item.get(key):
            return str(value)
    return ""


def _agent_identity_has_scoped_lane(
    agent_identity: Mapping[str, object] | None,
) -> TypeGuard[Mapping[str, object]]:
    return isinstance(agent_identity, dict) and bool(
        normalize_todo_claimed_by(agent_identity.get("agent_id"))
    )


def agent_scope_item_claimed_by(item: Mapping[str, object]) -> str | None:
    return normalize_todo_claimed_by(item.get("claimed_by"))


def agent_scope_item_excluded_agents(item: Mapping[str, object]) -> list[str]:
    return normalize_todo_excluded_agents(item.get("excluded_agents"))


def agent_scope_item_claimed_by_agent_or_unclaimed(
    item: dict[str, object], *, agent_id: str | None
) -> bool:
    return todo_item_claimed_by_agent_or_unclaimed(item, agent_id=agent_id)


def agent_scope_item_matches_agent_or_unclaimed(
    item: dict[str, object], *, agent_id: str | None
) -> bool:
    normalized_agent_id = normalize_todo_claimed_by(agent_id)
    if not normalized_agent_id:
        return True
    if todo_item_excludes_agent(item, agent_id=normalized_agent_id):
        return False
    return agent_scope_item_claimed_by_agent_or_unclaimed(item, agent_id=normalized_agent_id)


def agent_scope_count_advancement_items(items: object, *, claimed_by: str | None = None) -> int:
    if not isinstance(items, list):
        return 0
    normalized_claimed_by = (
        "__unclaimed__"
        if claimed_by == "__unclaimed__"
        else normalize_todo_claimed_by(claimed_by)
        if claimed_by is not None
        else None
    )
    count = 0
    for item in items:
        if (
            not isinstance(item, dict)
            or not todo_item_is_actionable_open(item)
            or todo_item_task_class(item) != TODO_TASK_CLASS_ADVANCEMENT
        ):
            continue
        item_claimed_by = agent_scope_item_claimed_by(item)
        if normalized_claimed_by == "__unclaimed__":
            if item_claimed_by:
                continue
        elif normalized_claimed_by is not None and item_claimed_by != normalized_claimed_by:
            continue
        count += 1
    return count


def _selectable_unclaimed_advancement_count(agent_todo_summary: Mapping[str, object]) -> int:
    executable_items = agent_todo_summary.get("executable_backlog_items")
    source_items = (
        executable_items if isinstance(executable_items, list) else agent_todo_summary.get("unclaimed_priority_open_items")
    )
    return agent_scope_count_advancement_items(source_items, claimed_by="__unclaimed__")


def _first_compact_todo_id(items: object) -> str | None:
    for item in _dict_items(items):
        if todo_id := normalize_todo_id(item.get("todo_id")):
            return todo_id
    return None


def _build_frontier_hint(
    agent_id: str,
    decision: AgentLaneFrontierHintDecision,
    *,
    reason_code: str,
    source: str = "agent_scope_frontier",
    quiet_noop_allowed: bool = False,
    target_todo_id: str | None = None,
    next_cli_action: str | None = None,
) -> dict[str, object]:
    """Construct the structured hint projection for a scoped agent frontier."""
    hint: dict[str, object] = {
        "schema_version": AGENT_LANE_FRONTIER_HINT_SCHEMA_VERSION,
        "decision": decision.value,
        "agent_id": agent_id,
        "agent_model": "peer_v1",
        "source": source,
        "reason_code": reason_code,
        "quiet_noop_allowed": quiet_noop_allowed,
        "uses_structured_frontier": True,
    }
    if target_todo_id:
        hint["target_todo_id"] = target_todo_id
    if next_cli_action:
        hint["next_cli_action"] = next_cli_action
    return hint


def _successor_replan_frontier_hint(
    frontier: Mapping[str, object], *, goal_id: str, agent_id: str
) -> dict[str, object] | None:
    """Select the highest-precedence hint when successor replan is required."""
    if cleared_todo_id := _first_compact_todo_id(frontier.get("cleared_without_successor_handoff_gates")):
        return _build_frontier_hint(
            agent_id,
            AgentLaneFrontierHintDecision.RECORD_NO_FOLLOWUP,
            reason_code="cleared_handoff_without_successor",
            target_todo_id=cleared_todo_id,
            next_cli_action=(
                f"loopx todo complete --goal-id {goal_id} --todo-id {cleared_todo_id} "
                f"--agent-id {agent_id} --no-follow-up --evidence '<public-safe rationale>'"
            ),
        )
    if frontier.get("dependency_cycle_candidates"):
        # The typed replan carries the repair; no legacy hint describes dependency repair safely.
        return None
    if monitor_candidate := _first_dict(frontier, "monitor_blocked_resume_candidates"):
        monitor_blocker_id = normalize_todo_id(monitor_candidate.get("blocking_monitor_todo_id"))
        target_todo_id = normalize_todo_id(monitor_candidate.get("todo_id"))
        return _build_frontier_hint(
            agent_id,
            AgentLaneFrontierHintDecision.ADD_NEXT_ADVANCEMENT,
            reason_code="resume_blocked_by_open_monitor",
            target_todo_id=target_todo_id or monitor_blocker_id,
            next_cli_action=(
                f"loopx todo complete --goal-id {goal_id} --todo-id {monitor_blocker_id} "
                f"--agent-id {agent_id} --evidence '<validated gate evidence>'"
                if monitor_blocker_id
                else None
            ),
        )
    if route_candidate := _first_dict(frontier, "route_continuation_replan_candidates"):
        route_target = (
            normalize_todo_id(route_candidate.get("todo_id"))
            or normalize_todo_id(route_candidate.get("route_id"))
            or normalize_todo_id(route_candidate.get("route_key"))
        )
        return _build_frontier_hint(
            agent_id,
            AgentLaneFrontierHintDecision.ADD_NEXT_ADVANCEMENT,
            reason_code="route_continuation_replan_required",
            target_todo_id=route_target,
            next_cli_action=(
                f"loopx todo add --goal-id {goal_id} --role agent "
                "--text '<public-safe route continuation advancement todo>'"
            ),
        )
    return _build_frontier_hint(
        agent_id,
        AgentLaneFrontierHintDecision.ADD_NEXT_ADVANCEMENT,
        reason_code="successor_replan_required",
        target_todo_id=_first_compact_todo_id(frontier.get("deferred_resume_candidates")),
    )


_WAIT_HINT_CANDIDATE_KEYS: tuple[tuple[str, str], ...] = (
    ("blocked_todo_wait_candidates", "current_agent_blocker"),
    ("blocked_successor_wait_candidates", "blocked_successor_resume_pending"),
    ("blocking_handoff_gates", "blocked_by_other_agent_frontier"),
    ("other_agent_claimed_items", "blocked_by_other_agent_frontier"),
)


def _wait_frontier_hint(frontier: Mapping[str, object], *, agent_id: str) -> dict[str, object]:
    """Select the wait-blocker hint in precedence order."""
    for key, reason_code in _WAIT_HINT_CANDIDATE_KEYS:
        if target_todo_id := _first_compact_todo_id(frontier.get(key)):
            return _build_frontier_hint(
                agent_id,
                AgentLaneFrontierHintDecision.QUIET_NOOP_BLOCKER,
                reason_code=reason_code,
                target_todo_id=target_todo_id,
                quiet_noop_allowed=True,
            )
    return _build_frontier_hint(
        agent_id,
        AgentLaneFrontierHintDecision.ADD_NEXT_ADVANCEMENT,
        reason_code="no_current_agent_advancement_todo",
        quiet_noop_allowed=True,
    )


def _select_and_compact_candidates(
    items: Sequence[dict[str, object]],
    *,
    predicate: Callable[[dict[str, object]], bool],
    identity_keys: tuple[str, ...] = ("todo_id", "index", "text"),
    require_identity: bool = False,
    copy_fields: tuple[str, ...] = (),
    copy_truthy_only: bool = False,
    defaults: Mapping[str, object] | None = None,
) -> list[dict[str, object]]:
    """Filter, deduplicate, compact, and sort todo candidate records."""
    unique: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in items:
        if not predicate(item):
            continue
        identity = _todo_identity(item, keys=identity_keys)
        if (require_identity and not identity) or identity in seen:
            continue
        seen.add(identity)
        unique.append(item)
    compacts = compact_todo_summary_items(unique, strip_text=True)
    for item, compact in zip(unique, compacts, strict=True):
        if defaults:
            compact.update(defaults)
        for field in copy_fields:
            value = item.get(field)
            if value if copy_truthy_only else value is not None:
                compact[field] = value
    return sorted(compacts, key=todo_presentation_sort_key)


def _collect_lane_or_fallback(
    summary: Mapping[str, object],
    *,
    lane_keys: tuple[str, ...],
    fallback_key: str,
    fallback_predicate: Callable[[dict[str, object]], bool],
) -> list[dict[str, object]]:
    """Collect candidate rows from lane keys, falling back when all lane lists are empty."""
    candidates = [item for key in lane_keys for item in _dict_items(summary.get(key))]
    if candidates:
        return candidates
    return [item for item in _dict_items(summary.get(fallback_key)) if fallback_predicate(item)]


def _agent_scope_deferred_resume_candidates(
    agent_todo_summary: Mapping[str, object], *, agent_id: str | None
) -> list[dict[str, object]]:
    candidates = _collect_lane_or_fallback(
        agent_todo_summary,
        lane_keys=("current_agent_deferred_resume_candidates", "unclaimed_deferred_resume_candidates"),
        fallback_key="deferred_resume_candidates",
        fallback_predicate=lambda item: agent_scope_item_claimed_by_agent_or_unclaimed(item, agent_id=agent_id),
    )
    return _select_and_compact_candidates(
        candidates,
        predicate=lambda item: (
            not todo_item_excludes_agent(item, agent_id=agent_id)
            and item.get("resume_ready") is True
            and todo_item_is_deferred(item)
        ),
    )


def _agent_scope_monitor_blocked_resume_candidates(
    agent_todo_summary: Mapping[str, object] | None, *, agent_id: str | None
) -> list[dict[str, object]]:
    if not isinstance(agent_todo_summary, Mapping):
        return []
    keys = (
        ("current_agent_monitor_blocked_resume_candidates", "unclaimed_monitor_blocked_resume_candidates")
        if agent_id
        else ("monitor_blocked_resume_candidates",)
    )
    candidates = [item for key in keys for item in _dict_items(agent_todo_summary.get(key))]
    # The typed resume-planning owner already selected this repair lane; preserve executor scope only.
    return _select_and_compact_candidates(
        candidates,
        predicate=lambda item: (
            not todo_item_excludes_agent(item, agent_id=agent_id)
            and todo_item_task_class(item) == TODO_TASK_CLASS_ADVANCEMENT
            and item.get("resume_ready") is False
        ),
        copy_fields=("blocking_monitor_todo_id",),
        copy_truthy_only=True,
    )


def _agent_scope_handoff_gates_by_state(
    agent_todo_summary: Mapping[str, object],
    *,
    agent_id: str | None,
    gate_state: str,
    preferred_key: str,
) -> list[dict[str, object]]:
    if not agent_id:
        return []
    raw_gates = agent_todo_summary.get(preferred_key)
    if not isinstance(raw_gates, list):
        raw_gates = agent_todo_summary.get("handoff_gates")
    selected: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in _dict_items(raw_gates):
        if agent_id not in agent_scope_item_excluded_agents(item) or item.get("gate_state") != gate_state:
            continue
        identity = _todo_identity(item)
        if identity in seen:
            continue
        seen.add(identity)
        selected.append({**item, "text": str(item.get("text") or "").strip()})
    return selected


def agent_scope_blocking_handoff_gates(
    agent_todo_summary: Mapping[str, object], *, agent_id: str | None
) -> list[dict[str, object]]:
    selected = _agent_scope_handoff_gates_by_state(
        agent_todo_summary,
        agent_id=agent_id,
        gate_state=HandoffGateState.BLOCKING.value,
        preferred_key="current_agent_handoff_gates",
    )
    return sorted(selected, key=todo_presentation_sort_key)


def _agent_scope_route_continuation_replan_candidates(
    agent_todo_summary: Mapping[str, object], *, agent_id: str
) -> list[dict[str, object]]:
    candidates = _collect_lane_or_fallback(
        agent_todo_summary,
        lane_keys=(
            "current_agent_route_continuation_replan_candidates",
            "unclaimed_route_continuation_replan_candidates",
        ),
        fallback_key="route_continuation_replan_candidates",
        fallback_predicate=lambda item: agent_scope_item_matches_agent_or_unclaimed(item, agent_id=agent_id),
    )
    return _select_and_compact_candidates(
        candidates,
        predicate=lambda item: (
            agent_scope_item_matches_agent_or_unclaimed(item, agent_id=agent_id)
            and item.get("route_continuation_replan_required") is not False
        ),
        identity_keys=("todo_id", "route_id", "route_key", "index", "text"),
        require_identity=True,
        copy_fields=("route_continuation_reason", "route_id", "route_key"),
        defaults={"route_continuation_replan_required": True},
    )


@dataclass(frozen=True)
class _AgentScopeNoCandidateContext:
    agent_id: str
    summary: Mapping[str, object]
    current_agent_count: int
    unclaimed_count: int
    has_advancement_contract: bool

    def counts(self, **extra: int) -> dict[str, int]:
        return {
            "current_agent_claimed_advancement_count": self.current_agent_count,
            "unclaimed_advancement_count": self.unclaimed_count,
            **extra,
        }


def _blocking_handoff_copy(agent_id: str, owner: str) -> tuple[str, str]:
    """Return shared ``reason`` and ``recommended_action`` prose for blocking handoffs."""
    reason = (
        f"current agent {agent_id} has no current/unclaimed advancement "
        f"candidate; blocking handoff work is claimed by {owner}"
    )
    recommended_action = (
        f"Keep {agent_id} active but quiet: wait for {owner} to finish the "
        "blocking handoff, reassign it, or create a concrete current-agent/"
        "unclaimed advancement todo before delivery."
    )
    return reason, recommended_action

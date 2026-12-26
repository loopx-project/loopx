"""Supporting projections and payload-assembly helpers for active and settled quota packets."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, cast

from ..goals.goal_vision_policy import DEFAULT_PLANNING_HORIZON_GOAL
from ..runtime.decision_freshness import decision_freshness_warning as _decision_freshness_warning
from ..runtime.run_compaction import HUMAN_REWARD_LESSON_SCOPE_FIELDS
from ..runtime.promotion_readiness import promotion_readiness_warning as _promotion_readiness_warning
from ..scheduler.arbitration import SchedulerArbitration
from ..scheduler.execution_context import SchedulerExecutionContextResolution
from ..scheduler.scheduler_hint import build_scheduler_hint
from ..todos.contract import (
    normalize_explicit_todo_task_class,
    normalize_required_capabilities,
    normalize_required_write_scopes,
    normalize_target_capabilities,
    normalize_todo_action_kind,
    normalize_todo_claimed_by,
    decision_scope_metadata_value,
    normalize_todo_id,
    normalize_todo_id_list,
    normalize_todo_required_decision_scopes,
)
from ..todos.user_gate import build_gate_prompt as _build_gate_prompt
from ..work_items.action_portfolio import build_quota_planning_packet
from .effective_action import EffectiveAction
from ..work_items.interaction_contract import (
    user_channel_action_required as _user_channel_action_required,
)
from .goal_boundary import (
    quota_execution_profile_summary as _quota_execution_profile_summary,
)
from .policy_constants import AUTONOMOUS_CANDIDATE_CONTEXT_FIELDS
from .recent_runs import goal_latest_runs as _goal_latest_runs
from .stall_repair import (
    stall_repair_blocked_action_scope,
    standing_decision_authority_payload_from_status_item as _standing_decision_authority_payload_from_status_item,
)

if TYPE_CHECKING:
    from .should_run_packet import _QuotaDecisionRoute
    from .should_run_prepare import _QuotaDecisionPreparation

_LEADING_ACTION_PREFIX_RE = re.compile(
    r"^(?:\[[^\]]+\]\s*|todo_[a-z0-9_-]+:\s*|p[0-4]:\s*|(?:agent|user|owner|codex)\s*:\s*)+",
    re.IGNORECASE,
)
_BARE_PRIORITY_RE = re.compile(r"^\[?p[0-4]\]?$", re.IGNORECASE)


def _normalized_phrase(value: object) -> str:
    return " ".join(str(value or "").strip().split()).casefold()


def _normalized_action_body(value: object) -> str:
    collapsed = " ".join(str(value or "").strip().split())
    stripped = _LEADING_ACTION_PREFIX_RE.sub("", collapsed).strip()
    return (stripped or collapsed).casefold()


def _string_tokens(value: object) -> set[str]:
    items: Iterable[object] = value if isinstance(value, (list, tuple, set)) else (value,)
    return {text for item in items if (text := str(item or "").strip().lower())}


def _decision_scopes(value: object) -> list[dict[str, str]]:
    # The Todo contract accepts a list of scope objects or delimited metadata.
    return normalize_todo_required_decision_scopes([value] if isinstance(value, Mapping) else value)


@dataclass(frozen=True, slots=True)
class _SelectionScopeContext:
    todo_ids: frozenset[str]
    agent_ids: frozenset[str]
    task_classes: frozenset[str]
    capability_ids: frozenset[str]
    work_lane_fields: dict[str, str]
    action_kinds: frozenset[str]
    target_keys: frozenset[str]
    scope_keys: frozenset[str]
    decision_scope_ids: frozenset[str]

    @property
    def has_structured_targets(self) -> bool:
        return bool(
            self.todo_ids
            or self.task_classes
            or self.capability_ids
            or self.work_lane_fields
            or self.action_kinds
            or self.target_keys
            or self.scope_keys
        )


def _extract_selection_scope_context(
    sources: Sequence[Mapping[str, object] | None],
    *,
    work_lane: Mapping[str, object] | None,
) -> _SelectionScopeContext:
    todo_ids: set[str] = set()
    agent_ids: set[str] = set()
    task_classes: set[str] = set()
    capability_ids: set[str] = set()
    action_kinds: set[str] = set()
    target_keys: set[str] = set()
    scope_keys: set[str] = set()
    decision_scope_ids: set[str] = set()

    def collect_row(row: Mapping[str, object]) -> None:
        for key in ("todo_id", "selected_todo_id"):
            if todo_id := normalize_todo_id(row.get(key)):
                todo_ids.add(todo_id)
        for key in ("claimed_by", "agent_id"):
            if agent_id := normalize_todo_claimed_by(row.get(key)):
                agent_ids.add(agent_id)
        for key in ("task_class", "lane"):
            if task_class := normalize_explicit_todo_task_class(row.get(key)):
                task_classes.add(task_class)
        for key in ("capability_id", "capability_ids"):
            capability_ids.update(_string_tokens(row.get(key)))
        capability_ids.update(normalize_required_capabilities(row.get("required_capabilities")))
        capability_ids.update(normalize_target_capabilities(row.get("target_capabilities")))
        if action_kind := normalize_todo_action_kind(row.get("action_kind")):
            action_kinds.add(action_kind)
        for key in ("target_key", "route_id", "route_key"):
            target_keys.update(_string_tokens(row.get(key)))
        scope_keys.update(normalize_required_write_scopes(row.get("required_write_scopes")))
        for field in ("decision_scope", "required_decision_scopes"):
            for scope in _decision_scopes(row.get(field)):
                if identity := decision_scope_metadata_value(scope):
                    decision_scope_ids.add(identity)
                scope_keys.add(scope["scope_key"])
        for key in ("scope_key", "scope_keys", "target_scopes"):
            scope_keys.update(_string_tokens(row.get(key)))

    for source in sources:
        if not isinstance(source, Mapping):
            continue
        collect_row(source)
        monitor_due_items = source.get("monitor_due_items")
        if isinstance(monitor_due_items, list):
            for due_item in monitor_due_items:
                if isinstance(due_item, Mapping):
                    collect_row(due_item)

    work_lane_fields: dict[str, str] = {}
    if isinstance(work_lane, Mapping):
        collect_row(work_lane)
        for key in ("lane", "next_lane", "obligation", "monitor_kind", "selected_todo_id"):
            value = str(work_lane.get(key) or "").strip().lower()
            if value:
                work_lane_fields[key] = value

    return _SelectionScopeContext(
        todo_ids=frozenset(todo_ids),
        agent_ids=frozenset(agent_ids),
        task_classes=frozenset(task_classes),
        capability_ids=frozenset(capability_ids),
        work_lane_fields=work_lane_fields,
        action_kinds=frozenset(action_kinds),
        target_keys=frozenset(target_keys),
        scope_keys=frozenset(scope_keys),
        decision_scope_ids=frozenset(decision_scope_ids),
    )


def _merged_lesson_scope(lesson: Mapping[str, object]) -> dict[str, object]:
    merged: dict[str, object] = dict(lesson)
    for nested_key in ("target", "scope"):
        nested = lesson.get(nested_key)
        if isinstance(nested, Mapping):
            for key, value in nested.items():
                if key not in merged and value is not None:
                    merged[key] = value
    return merged


def _match_lesson_structured_scope(
    lesson: Mapping[str, object],
    context: _SelectionScopeContext,
) -> tuple[bool, dict[str, object]]:
    """Evaluate structured scope fields on a lesson against the active selection."""
    fields = _merged_lesson_scope(lesson)
    lesson_agents = {
        agent
        for key in ("claimed_by", "agent_id")
        if (agent := normalize_todo_claimed_by(fields.get(key)))
    }
    if lesson_agents and not (lesson_agents & context.agent_ids):
        return True, {}

    lesson_todo_ids = set(normalize_todo_id_list(fields.get("todo_id"))) | set(
        normalize_todo_id_list(fields.get("todo_ids"))
    )
    lesson_task_class = normalize_explicit_todo_task_class(fields.get("task_class"))
    lesson_capabilities = (
        _string_tokens(fields.get("capability_id"))
        | _string_tokens(fields.get("capability_ids"))
        | set(normalize_required_capabilities(fields.get("required_capabilities")))
    )
    lesson_work_lane = fields.get("work_lane")
    lesson_action_kind = normalize_todo_action_kind(fields.get("action_kind"))
    lesson_target_keys = _string_tokens(fields.get("target_key"))
    lesson_scope_keys = (
        _string_tokens(fields.get("scope_key"))
        | _string_tokens(fields.get("scope_keys"))
        | _string_tokens(fields.get("target_scopes"))
    )

    matched: dict[str, object] = {}
    if "decision_scope" in fields:
        identities = {decision_scope_metadata_value(scope) for scope in _decision_scopes(fields["decision_scope"])}
        exact = sorted(context.decision_scope_ids.intersection(identities))
        if not exact:
            return True, {}
        matched["scope_key"] = exact[0]

    if not (
        matched
        or lesson_todo_ids
        or lesson_task_class
        or lesson_capabilities
        or lesson_work_lane is not None
        or lesson_action_kind
        or lesson_target_keys
        or lesson_scope_keys
    ):
        return False, {}

    if lesson_agents:
        matched["claimed_by"] = sorted(lesson_agents & context.agent_ids)[0]
    set_checks: tuple[tuple[str, set[str], frozenset[str]], ...] = (
        ("todo_id", lesson_todo_ids, context.todo_ids),
        ("capability_id", lesson_capabilities, context.capability_ids),
        ("target_key", lesson_target_keys, context.target_keys),
        ("scope_key", lesson_scope_keys, context.scope_keys | context.decision_scope_ids),
    )
    for field_name, required_set, available_set in set_checks:
        if required_set:
            overlap = sorted(required_set & available_set)
            if not overlap:
                return True, {}
            matched.setdefault(field_name, overlap[0])
    for field_name, required_value, available_set in (
        ("task_class", lesson_task_class, context.task_classes),
        ("action_kind", lesson_action_kind, context.action_kinds),
    ):
        if required_value:
            if required_value not in available_set:
                return True, {}
            matched[field_name] = required_value
    if lesson_work_lane is not None:
        if isinstance(lesson_work_lane, Mapping):
            expected_pairs = {
                str(key): str(val).strip().lower()
                for key, val in lesson_work_lane.items()
                if val is not None and str(val).strip()
            }
            if not expected_pairs or any(
                context.work_lane_fields.get(key) != val
                for key, val in expected_pairs.items()
            ):
                return True, {}
            matched["work_lane"] = expected_pairs
        else:
            lane_value = str(lesson_work_lane or "").strip().lower()
            if not lane_value or lane_value not in {
                context.work_lane_fields.get("lane"),
                context.work_lane_fields.get("obligation"),
            }:
                return True, {}
            matched["work_lane"] = lane_value

    return True, matched


def _recent_reward_lessons(status_payload: Mapping[str, object], *, goal_id: str) -> list[dict[str, object]]:
    lessons: list[dict[str, object]] = []
    for run in _goal_latest_runs(cast(dict[str, Any], status_payload), goal_id=goal_id):
        raw_reward = run.get("human_reward")
        reward = raw_reward if isinstance(raw_reward, Mapping) else {}
        raw_lesson = reward.get("lesson")
        lesson = raw_lesson if isinstance(raw_lesson, Mapping) else {}
        if not lesson:
            continue
        raw_avoid = lesson.get("avoid")
        raw_prefer = lesson.get("prefer")
        entry: dict[str, object] = {
            "generated_at": run.get("generated_at"),
            "decision": reward.get("decision"),
            "reward": reward.get("reward"),
            "kind": lesson.get("kind"),
            "summary": lesson.get("summary"),
            "avoid": raw_avoid if isinstance(raw_avoid, list) else [],
            "prefer": raw_prefer if isinstance(raw_prefer, list) else [],
        }
        for key in HUMAN_REWARD_LESSON_SCOPE_FIELDS:
            if key in lesson and lesson[key] is not None:
                entry[key] = lesson[key]
        lessons.append(entry)
    return lessons


def _match_unstructured_avoid(
    lesson: Mapping[str, object],
    avoid_text: str,
    *,
    context: _SelectionScopeContext,
    structured_keys: frozenset[str],
    action_body: str,
) -> dict[str, object] | None:
    base: dict[str, object] = {
        "generated_at": lesson.get("generated_at"),
        "decision": lesson.get("decision"),
        "kind": lesson.get("kind"),
        "summary": lesson.get("summary"),
        "avoid": avoid_text,
    }
    if (avoid_todo_id := normalize_todo_id(avoid_text)) and avoid_todo_id in context.todo_ids:
        return {**base, "match_kind": "structured_todo_id", "matched_scope": {"todo_id": avoid_todo_id}}
    if avoid_text.lower() in structured_keys:
        return {**base, "match_kind": "structured_scope"}
    avoid_norm = _normalized_phrase(avoid_text)
    if (
        action_body
        and len(avoid_norm) >= 2
        and not _BARE_PRIORITY_RE.fullmatch(avoid_norm)
        and avoid_norm in action_body
    ):
        return {**base, "match_kind": "exact_phrase"}
    return None


def _reward_lesson_projection_warning(
    status_payload: Mapping[str, object],
    *,
    goal_id: str,
    recommended_action: str | None,
    selected_todo: Mapping[str, object] | None = None,
    work_lane: Mapping[str, object] | None = None,
    agent_identity: Mapping[str, object] | None = None,
    agent_lane_next_action: Mapping[str, object] | None = None,
    item: Mapping[str, object] | None = None,
    project_asset: Mapping[str, object] | None = None,
) -> dict[str, object] | None:
    action = str(recommended_action or "").strip()
    context = _extract_selection_scope_context(
        (selected_todo, agent_lane_next_action, agent_identity, item, project_asset),
        work_lane=work_lane,
    )
    if not action and not context.has_structured_targets:
        return None
    action_body = _normalized_action_body(action)
    structured_keys = (context.action_kinds | context.capability_ids | context.target_keys
                       | context.scope_keys | context.decision_scope_ids)
    matches: list[dict[str, object]] = []
    for lesson in _recent_reward_lessons(status_payload, goal_id=goal_id):
        raw_avoid = lesson.get("avoid")
        if not isinstance(raw_avoid, list):
            continue
        avoid_values = [text for value in raw_avoid if (text := str(value or "").strip())]
        if not avoid_values:
            continue
        has_structured, matched_scope = _match_lesson_structured_scope(lesson, context)
        if has_structured:
            if matched_scope:
                matches.append(
                    {
                        "generated_at": lesson.get("generated_at"),
                        "decision": lesson.get("decision"),
                        "kind": lesson.get("kind"),
                        "summary": lesson.get("summary"),
                        "avoid": avoid_values[0],
                        "match_kind": "structured_scope",
                        "matched_scope": matched_scope,
                    }
                )
            continue
        for avoid_text in avoid_values:
            if match := _match_unstructured_avoid(
                lesson,
                avoid_text,
                context=context,
                structured_keys=structured_keys,
                action_body=action_body,
            ):
                matches.append(match)
    if not matches:
        return None
    return {
        "schema_version": "reward_lesson_projection_warning_v0",
        "source": "run_history.human_reward.lesson",
        "goal_id": goal_id,
        "message": (
            "recommended_action overlaps a recent human_reward lesson avoid rule; "
            "rebase the route or update the affected todo/next action before continuing"
        ),
        "recommended_action": action,
        "match_count": len(matches),
        "matches": matches[:3],
    }


def _attach_truthy_fields(payload: dict[str, Any], **fields: Any) -> None:
    payload.update({key: value for key, value in fields.items() if value})


def _dict_field(payload: Mapping[str, object], key: str) -> dict[str, Any] | None:
    value = payload.get(key)
    return cast(dict[str, Any], value) if isinstance(value, dict) else None


def _attach_quota_supporting_projections(
    payload: dict[str, Any],
    *,
    status_payload: dict[str, Any],
    item: dict[str, Any],
    project_asset: dict[str, Any],
    goal_id: str,
    selected_recommended_action: Any,
    state: str,
    user_todo_summary: dict[str, Any] | None,
    should_run: bool,
    state_action_projection_warning: dict[str, Any] | None,
    next_action_warning: dict[str, Any] | None,
    replan_obligation: dict[str, Any] | None,
    work_lane: Mapping[str, object] | None = None,
    notify_gate: bool = True,
) -> None:
    _attach_truthy_fields(
        payload,
        stale_latest_run_warning=_dict_field(item, "stale_latest_run_warning"),
        state_action_projection_warning=state_action_projection_warning,
        next_action_projection_warning=next_action_warning,
        backlog_hygiene_warning=_dict_field(item, "backlog_hygiene_warning"),
        completed_todo_archive_warning=_dict_field(item, "completed_todo_archive_warning"),
        autonomous_replan_obligation=replan_obligation,
        dreaming_proposal=_dict_field(item, "dreaming_proposal"),
        dreaming_lane_badge=_dict_field(item, "dreaming_lane_badge"),
        interface_budget_cadence=_dict_field(project_asset, "interface_budget_cadence"),
        decision_freshness_warning=_decision_freshness_warning(status_payload, goal_id=goal_id),
        promotion_readiness_warning=_promotion_readiness_warning(status_payload),
        reward_lesson_projection_warning=_reward_lesson_projection_warning(
            status_payload,
            goal_id=goal_id,
            recommended_action=selected_recommended_action,
            selected_todo=_dict_field(payload, "selected_todo"),
            work_lane=work_lane if work_lane is not None else _dict_field(payload, "work_lane"),
            agent_identity=_dict_field(payload, "agent_identity"),
            agent_lane_next_action=_dict_field(payload, "agent_lane_next_action"),
            item=item,
            project_asset=project_asset,
        ),
    )
    if state == "operator_gate" and (
        gate_prompt := _build_gate_prompt(item, user_todo_summary=user_todo_summary)
    ):
        payload["gate_prompt"] = gate_prompt
        if notify_gate:
            payload["notify_user_on_gate"] = True
    _attach_truthy_fields(
        payload, next_handoff_condition=item.get("next_handoff_condition"),
        agent_command=item.get("agent_command") if should_run else None,
    )


def _interaction_runtime_root(
    runtime_root: str | Path | None,
    status_payload: Mapping[str, Any],
) -> str | None:
    if runtime_root:
        return str(runtime_root)
    raw_runtime_root = status_payload.get("runtime_root")
    return str(raw_runtime_root) if raw_runtime_root else None


def _compact_autonomous_candidate_context(
    value: Any,
    *,
    goal_id: str | None = None,
    limit: int = 3,
) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    compact = {field: value[field] for field in AUTONOMOUS_CANDIDATE_CONTEXT_FIELDS if field in value}
    items = compact.get("items")
    if isinstance(items, list):
        compact_items: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if goal_id and str(item.get("goal_id") or "") != goal_id:
                continue
            compact_item = {
                key: item[key]
                for key in ("goal_id", "task_class", "text")
                if item.get(key) is not None
            }
            if compact_item:
                compact_items.append(compact_item)
            if len(compact_items) >= limit:
                break
        if not compact_items:
            return None
        compact["items"] = compact_items
        compact["open_count"] = len(compact_items)
    return compact or None


def _scheduler_hint(
    payload: dict[str, Any], *, arbitration: SchedulerArbitration | None = None, include_detail: bool = False,
    codex_app_scheduler_state: dict[str, Any] | None = None, available_capabilities: Any = None, codex_app_current_rrule: Any = None,
    codex_app_automation_id: Any = None,
    scheduler_execution_context: Mapping[str, Any] | SchedulerExecutionContextResolution | None = None,
) -> dict[str, Any]:
    return build_scheduler_hint(
        payload,
        user_action_required=_user_channel_action_required(payload),
        arbitration=arbitration,
        include_detail=include_detail,
        codex_app_scheduler_state=codex_app_scheduler_state,
        available_capabilities=available_capabilities, codex_app_current_rrule=codex_app_current_rrule,
        codex_app_automation_id=codex_app_automation_id,
        scheduler_execution_context=scheduler_execution_context,
    )


def _planning_projections(
    prepared: _QuotaDecisionPreparation,
    route: _QuotaDecisionRoute,
    *,
    include_detail: bool,
    turn_instance_id: str | None,
    automatic_todo_ids: tuple[str, ...] = (),
) -> dict[str, Any]:
    selection_available = route.normal_delivery_allowed or bool(
        route.workspace_repair_allowed
        and prepared.workspace_guard
        and prepared.normal_delivery_allowed
    )
    projection_enabled = bool(
        route.should_run
        and selection_available
        and prepared.receipt_bound_todo_id is None
        and prepared.requested_action_todo_id is None
        and not route.receipt_bound_replan_decision
        and not prepared.agent_monitor_only
    )
    return build_quota_planning_packet(
        projection_enabled=projection_enabled,
        automatic_todo_ids=automatic_todo_ids,
        advancement_choice=(
            (prepared.agent_todo_summary or {}).get("advancement_choice")
            if projection_enabled and route.effective_action == EffectiveAction.NORMAL_RUN
            and not route.replan_decision_allowed
            and (route.agent_lane_next_action or {}).get("source") != "authoritative_agent_todo" else None
        ),
        include_detail=include_detail,
        goal_id=prepared.safe_goal_id,
        selected=route.agent_lane_next_action,
        agent_id=normalize_todo_claimed_by(
            (prepared.agent_identity or {}).get("agent_id")
        ),
        agent_todo_summary=prepared.agent_todo_summary,
        agent_todo_source_items=prepared.agent_todo_planning_source_items,
        capability_gate=prepared.capability_gate,
        blocked_priority_fallback=prepared.blocked_priority_fallback,
        goal_frontier_projection=prepared.goal_frontier_projection,
        source_status=prepared.status_payload,
        planning_horizon_goal=(prepared.project_asset.get("execution_profile") or {}).get("planning_horizon_goal", DEFAULT_PLANNING_HORIZON_GOAL),
        replan_selection_context=(
            {
                "has_turn_identity": bool(turn_instance_id),
                "should_run": route.should_run,
                "receipt_bound": bool(
                    prepared.receipt_bound_todo_id or route.receipt_bound_replan_decision
                ),
                "selection_requested": prepared.requested_action_todo_id is not None,
                "monitor_only": prepared.agent_monitor_only,
            }
            if route.replan_decision_allowed else None
        ),
    )


def _with_lane_recommendation(
    prepared: _QuotaDecisionPreparation, agent_lane_next_action: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Decorate selected work; preserve replay's frozen execution packet."""
    source = prepared.item.get("recommendation_context")
    if isinstance(source, dict) and isinstance(agent_lane_next_action, dict) and not prepared.guarded_agent_lane_next_action:
        from ..goals.goal_frontier.semantic_history import latest_lane_recommendation_from_status
        from ..work_items.recommendation_source_io import lane_recommendation_context
        actor = agent_lane_next_action.get("agent_id")
        task = next((task for task in prepared.agent_todo_planning_source_items
            if task.get("todo_id") == agent_lane_next_action.get("todo_id")), None)
        context = lane_recommendation_context(source, agent_id=actor,
            selected_todo=agent_lane_next_action, task=task,
            prior_resolution=latest_lane_recommendation_from_status(
                prepared.status_payload, goal_id=prepared.safe_goal_id, agent_id=cast(str, actor)))
        agent_lane_next_action = context["selected_todo"]
    return agent_lane_next_action


def _quota_payload_context(prepared: _QuotaDecisionPreparation, route: _QuotaDecisionRoute) -> dict[str, Any]:
    return {
        **_standing_decision_authority_payload_from_status_item(
            prepared.item,
            project_asset=prepared.project_asset,
            agent_id=normalize_todo_claimed_by(
                (prepared.agent_identity or {}).get("agent_id")
            ),
        ),
        "ok": prepared.goal_health_ok
            or route.self_repair_allowed
            or route.capability_repair_allowed
            or route.workspace_repair_allowed,
        "status_health_ok": prepared.goal_health_ok,
        "mode": "should-run",
        "goal_id": prepared.safe_goal_id,
        "registry": prepared.status_payload.get("registry"),
        "runtime_root": prepared.status_payload.get("runtime_root"),
        "goal_state_file": prepared.goal_state_file,
        "quota": route.quota,
        "state": route.state,
        "blocked_action_scope": stall_repair_blocked_action_scope(prepared.stall_self_repair)
            or route.quota.get("blocked_action_scope"),
        "safe_bypass_allowed": bool(route.quota.get("safe_bypass_allowed")),
        "safe_bypass_kind": route.quota.get("safe_bypass_kind"),
        "safe_bypass_policy": route.quota.get("safe_bypass_policy"),
        "waiting_on": prepared.item.get("waiting_on"),
        "status": prepared.item.get("status"),
        "lifecycle_phase": prepared.item.get("lifecycle_phase"),
        "lifecycle_flags": prepared.item.get("lifecycle_flags"),
        "source": prepared.item.get("source"),
        "project_asset_source": prepared.item.get("project_asset_source"),
        "active_state_next_action": route.active_state_next_action_text or None,
        "latest_run_recommended_action": route.latest_run_recommended_action_text or None,
        "execution_profile": _quota_execution_profile_summary(
                prepared.project_asset.get("execution_profile")
            )
            if prepared.project_asset
            else None,
        "long_task_cadence_hint": cast(dict[str, Any], prepared.item.get("long_task_cadence_hint"))
            if isinstance(prepared.item.get("long_task_cadence_hint"), dict)
            else None,
        "handoff_readiness": prepared.item.get("handoff_readiness"),
        "goal_boundary": (
            {**(prepared.goal_boundary or {}), "handoff_mode": prepared.item["handoff_mode"]}
            if prepared.item.get("handoff_mode") is not None else prepared.goal_boundary
        ),
        "plan_summary": prepared.plan.get("summary")
    }

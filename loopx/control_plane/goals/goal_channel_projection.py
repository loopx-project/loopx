"""Python facade for TypeScript-owned read-only Goal Channel projection."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

from ..effect_runtime import effect_runtime_result
from .goal_channel_projection_contracts import (
    GOAL_CHANNEL_PROJECTION_SCHEMA_VERSION as GOAL_CHANNEL_PROJECTION_SCHEMA_VERSION,
    PRIVATE_VALUE_HINTS as PRIVATE_VALUE_HINTS,
    RAW_MATERIAL_KEY_HINTS as RAW_MATERIAL_KEY_HINTS,
    GoalChannelDecisionFrame as GoalChannelDecisionFrame,
    GoalChannelSourceRefs as GoalChannelSourceRefs,
    GoalChannelSourceWarning as GoalChannelSourceWarning,
    GoalChannelTruthContract as GoalChannelTruthContract,
    _TodoRole,
    _as_mapping as _as_mapping,
    _as_mappings as _as_mappings,
    _first_text as _first_text,
    _mapping_or_empty,
    _private_value as _private_value,
    _project_asset as _project_asset,
    _raw_material_keys as _raw_material_keys,
    _text as _text,
    compact_goal_channel_text as compact_goal_channel_text,
)


_RUN_RENDERED_FIELDS: frozenset[str] = frozenset(
    {"generated_at", "classification", "health_check", "recommended_action"}
)
_STATUS_ITEM_RENDERED_FIELDS: frozenset[str] = frozenset(
    {"display_name", "domain", "recommended_action", "status", "waiting_on"}
)
_PROJECT_ASSET_RENDERED_FIELDS: frozenset[str] = frozenset(
    {
        "active_state_updated_at",
        "display_name",
        "next_action",
        "open_gates",
        "quota",
        "state_updated_at",
        "status_generated_at",
    }
)
_TODO_CANDIDATE_KEYS: tuple[str, ...] = (
    "first_open_items",
    "first_executable_items",
    "open_items",
    "backlog_items",
    "items",
)
_MAX_SCALAR_BYTES = 4096
_MAX_RENDERED_TEXT_CHARS = 512
_MAX_INLINE_CONTAINER_NODES = 64


def _plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(entry) for entry in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _record_raw_summary(value: object, summary_keys: dict[str, object]) -> bool:
    if isinstance(value, Mapping):
        has_private = False
        for key, child in value.items():
            key_str = str(key)
            if _record_raw_summary(child, summary_keys):
                summary_keys[key_str] = "/private/"
                has_private = True
            else:
                summary_keys.setdefault(key_str, 0)
            if _private_value(key_str):
                has_private = True
        return has_private
    if isinstance(value, (list, tuple)):
        has_private = False
        for child in value:
            if _record_raw_summary(child, summary_keys):
                has_private = True
        return has_private
    if isinstance(value, str):
        return _private_value(value)
    if value is None or isinstance(value, (bool, int, float)):
        return False
    return _private_value(str(value))


def _container_within_inline_budget(value: object, remaining: list[int]) -> bool:
    if remaining[0] <= 0:
        return False
    remaining[0] -= 1
    if isinstance(value, Mapping):
        for key, child in value.items():
            if len(str(key)) > _MAX_SCALAR_BYTES or not _container_within_inline_budget(child, remaining):
                return False
        return True
    if isinstance(value, (list, tuple)):
        return all(_container_within_inline_budget(child, remaining) for child in value)
    if isinstance(value, str):
        return len(value) <= _MAX_SCALAR_BYTES
    if value is None or isinstance(value, (bool, int, float)):
        return True
    return len(str(value)) <= _MAX_SCALAR_BYTES


def _compact_rendered_value(value: object, summary_keys: dict[str, object] | None = None) -> object:
    if isinstance(value, str):
        if len(value) <= _MAX_SCALAR_BYTES:
            return value
        return "/private/" if _private_value(value) else " ".join(value.split())[:_MAX_RENDERED_TEXT_CHARS]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (Mapping, list, tuple)):
        if _container_within_inline_budget(value, [_MAX_INLINE_CONTAINER_NODES]):
            return _plain_json(value)
        if summary_keys is not None and _record_raw_summary(value, summary_keys):
            return "/private/"
        return " ".join(str(_plain_json(value)).split())[:_MAX_RENDERED_TEXT_CHARS]
    text_val = str(value)
    if len(text_val) <= _MAX_SCALAR_BYTES:
        return text_val
    return "/private/" if _private_value(text_val) else " ".join(text_val.split())[:_MAX_RENDERED_TEXT_CHARS]


def _compact_value_for_raw_keys(value: object) -> object:
    if isinstance(value, str):
        if len(value) <= _MAX_SCALAR_BYTES:
            return value
        return "/private/" if _private_value(value) else ""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Mapping):
        if _container_within_inline_budget(value, [_MAX_INLINE_CONTAINER_NODES]):
            return _plain_json(value)
        summary: dict[str, object] = {}
        _record_raw_summary(value, summary)
        return summary
    if isinstance(value, (list, tuple)):
        if _container_within_inline_budget(value, [_MAX_INLINE_CONTAINER_NODES]):
            return _plain_json(value)
        summary = {}
        has_private = _record_raw_summary(value, summary)
        if summary:
            return [summary]
        return ["/private/"] if has_private else []
    text_val = str(value)
    if len(text_val) <= _MAX_SCALAR_BYTES:
        return text_val
    return "/private/" if _private_value(text_val) else ""


def _project_run_history_goal(
    run_history_goal: Mapping[str, object],
    *,
    max_runs: int | None = None,
    include_tail_summary: bool = True,
) -> dict[str, object]:
    projected: dict[str, object] = {}
    for key, value in run_history_goal.items():
        key_str = str(key)
        if key_str == "display_name":
            projected[key_str] = _compact_rendered_value(value)
        elif key_str == "latest_runs":
            continue
        elif include_tail_summary:
            projected[key_str] = _compact_value_for_raw_keys(value)

    raw_runs = run_history_goal.get("latest_runs")
    if isinstance(raw_runs, Sequence) and not isinstance(raw_runs, (str, bytes, bytearray)):
        head_limit = 5 if max_runs is None else max(0, max_runs)
        head_runs = raw_runs[:head_limit]
        tail_runs = raw_runs[head_limit:] if include_tail_summary else ()
        allowed_fields = frozenset({"generated_at"}) if max_runs == 1 else _RUN_RENDERED_FIELDS
        summary_keys: dict[str, object] = {}
        projected_runs: list[object] = []
        for entry in head_runs:
            if isinstance(entry, Mapping):
                projected_entry: dict[str, object] = {}
                for run_key, run_value in entry.items():
                    run_key_str = str(run_key)
                    if run_key_str in allowed_fields:
                        projected_entry[run_key_str] = _compact_rendered_value(run_value, summary_keys)
                    elif include_tail_summary:
                        if tail_runs:
                            if _record_raw_summary(run_value, summary_keys):
                                summary_keys[run_key_str] = "/private/"
                            else:
                                summary_keys.setdefault(run_key_str, 0)
                        else:
                            projected_entry[run_key_str] = _compact_value_for_raw_keys(run_value)
                projected_runs.append(projected_entry)
            elif include_tail_summary:
                if tail_runs and isinstance(entry, (list, tuple)):
                    projected_runs.append("/private/" if _record_raw_summary(entry, summary_keys) else None)
                else:
                    projected_runs.append(_compact_value_for_raw_keys(entry))
            else:
                projected_runs.append(None)

        tail_bare_private = False
        for entry in tail_runs:
            if _record_raw_summary(entry, summary_keys) and not isinstance(entry, Mapping):
                tail_bare_private = True

        if include_tail_summary and (summary_keys or tail_bare_private):
            while len(projected_runs) < 5:
                projected_runs.append(None)
            if summary_keys:
                projected_runs.append(summary_keys)
            if tail_bare_private:
                projected_runs.append("/private/")
        projected["latest_runs"] = projected_runs
    elif "latest_runs" in run_history_goal and include_tail_summary:
        projected["latest_runs"] = _compact_value_for_raw_keys(raw_runs)
    return projected


def _summarize_raw_only_value(value: object) -> object:
    if isinstance(value, str):
        return "/private/" if _private_value(value) else ""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Mapping):
        summary: dict[str, object] = {}
        _record_raw_summary(value, summary)
        return summary
    if isinstance(value, (list, tuple)):
        summary = {}
        has_private = _record_raw_summary(value, summary)
        if summary:
            return [summary]
        return ["/private/"] if has_private else []
    return "/private/" if _private_value(str(value)) else ""


def _project_channel_todo_summary(summary: Mapping[str, object]) -> dict[str, object]:
    winner: str | None = None
    for candidate_key in _TODO_CANDIDATE_KEYS:
        raw_val = summary.get(candidate_key)
        if isinstance(raw_val, (list, tuple)) and len(raw_val) > 0:
            winner = candidate_key
            break
    projected: dict[str, object] = {}
    for key, value in summary.items():
        key_str = str(key)
        if key_str == winner:
            projected[key_str] = _plain_json(value)
        elif (
            key_str in _TODO_CANDIDATE_KEYS
            and isinstance(value, (list, tuple))
            and len(value) == 0
        ):
            projected[key_str] = []
        else:
            projected[key_str] = _summarize_raw_only_value(value)
    return projected


def _slice_project_asset_for_wire(project_asset: Mapping[str, object]) -> dict[str, object]:
    projected: dict[str, object] = {}
    for key, value in project_asset.items():
        key_str = str(key)
        if key_str in _PROJECT_ASSET_RENDERED_FIELDS:
            projected[key_str] = _plain_json(value)
        elif key_str in {"agent_todos", "user_todos"} and isinstance(value, Mapping):
            projected[key_str] = _project_channel_todo_summary(value)
        else:
            projected[key_str] = _summarize_raw_only_value(value)
    return projected


def _project_status_item(status_item: Mapping[str, object]) -> dict[str, object]:
    projected: dict[str, object] = {}
    for key, value in status_item.items():
        key_str = str(key)
        if key_str in _STATUS_ITEM_RENDERED_FIELDS:
            projected[key_str] = _compact_rendered_value(value)
        elif key_str == "project_asset" and isinstance(value, Mapping):
            projected[key_str] = _slice_project_asset_for_wire(value)
        else:
            projected[key_str] = _summarize_raw_only_value(value)
    return projected


def _call_policy(operation: str, **params: object) -> object:
    response = effect_runtime_result(
        "goals.goal_channel_projection.policy",
        {"operation": operation, **{key: _plain_json(value) for key, value in params.items()}},
        large_local_snapshot=True,
    )
    if not isinstance(response, Mapping) or "result" not in response:
        raise RuntimeError("TypeScript goals.goal_channel_projection.policy returned invalid payload")
    return response["result"]


def _as_dict_result(value: object) -> dict[str, object]:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_list_of_dicts(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def _source_refs(
    *,
    status_payload: Mapping[str, object],
    project_asset: Mapping[str, object],
    run_history_goal: Mapping[str, object],
    review_packet: Mapping[str, object],
) -> GoalChannelSourceRefs:
    return cast(
        GoalChannelSourceRefs,
        _as_dict_result(
            _call_policy(
                "source_refs",
                status_payload=status_payload,
                project_asset=project_asset,
                run_history_goal=_project_run_history_goal(
                    run_history_goal, max_runs=1, include_tail_summary=False
                ),
                review_packet=review_packet,
            )
        ),
    )


def _compact_quota(
    quota_payload: Mapping[str, object],
    project_asset: Mapping[str, object],
) -> dict[str, object]:
    return _as_dict_result(
        _call_policy("compact_quota", quota_payload=quota_payload, project_asset=project_asset)
    )


def _todo_candidates(summary: Mapping[str, object]) -> list[dict[str, object]]:
    return _as_list_of_dicts(_call_policy("todo_candidates", summary=summary))


def _compact_todo(item: Mapping[str, object]) -> dict[str, object] | None:
    result = _call_policy("compact_todo", item=item)
    return dict(result) if isinstance(result, Mapping) else None


def _compact_todos(project_asset: Mapping[str, object], role: _TodoRole) -> list[dict[str, object]]:
    return _as_list_of_dicts(_call_policy("compact_todos", project_asset=project_asset, role=role))


def _user_gate_todos(user_todos: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    return _as_list_of_dicts(_call_policy("user_gate_todos", user_todos=list(user_todos)))


def _open_gates(
    *,
    quota_payload: Mapping[str, object],
    project_asset: Mapping[str, object],
    user_todos: Sequence[Mapping[str, object]],
    user_channel: Mapping[str, object] | None = None,
    user_gate_todos: Sequence[Mapping[str, object]] | None = None,
) -> list[dict[str, object]]:
    return _as_list_of_dicts(
        _call_policy(
            "open_gates",
            quota_payload=quota_payload,
            project_asset=project_asset,
            user_todos=list(user_todos),
            user_channel=user_channel,
            user_gate_todos=list(user_gate_todos) if user_gate_todos is not None else None,
        )
    )


def _compact_coordination_entry(item: Mapping[str, object]) -> dict[str, object]:
    return _as_dict_result(_call_policy("compact_coordination_entry", item=item))


def _compact_artifacts(artifacts: Sequence[Mapping[str, object]] | None) -> list[dict[str, object]]:
    return _as_list_of_dicts(
        _call_policy("compact_artifacts", artifacts=list(artifacts) if artifacts else [])
    )


def _recent_events(run_history_goal: Mapping[str, object]) -> list[dict[str, object]]:
    return _as_list_of_dicts(
        _call_policy(
            "recent_events",
            run_history_goal=_project_run_history_goal(
                run_history_goal, max_runs=5, include_tail_summary=False
            ),
        )
    )


def _source_warnings(raw_keys: Sequence[str]) -> list[GoalChannelSourceWarning]:
    return cast(
        list[GoalChannelSourceWarning],
        _as_list_of_dicts(_call_policy("source_warnings", raw_keys=list(raw_keys))),
    )


def build_goal_channel_projection(
    *,
    goal_id: str,
    status_item: Mapping[str, object] | None = None,
    status_payload: Mapping[str, object] | None = None,
    quota_payload: Mapping[str, object] | None = None,
    run_history_goal: Mapping[str, object] | None = None,
    review_packet: Mapping[str, object] | None = None,
    artifacts: Sequence[Mapping[str, object]] | None = None,
    active_leases: Sequence[Mapping[str, object]] | None = None,
    generated_at: str | None = None,
    runtime_root: object = None,
) -> dict[str, object]:
    """Build a read-only channel snapshot for a LoopX goal."""
    from .coordination_observation import (
        coordination_authority_transition,
        observe_goal_coordination,
    )

    observation = observe_goal_coordination(runtime_root=runtime_root, goal_id=str(goal_id))
    coordination_authority = coordination_authority_transition(observation)
    return _as_dict_result(
        _call_policy(
            "build_goal_channel_projection",
            goal_id=str(goal_id),
            status_item=_project_status_item(_mapping_or_empty(status_item)),
            status_payload=_mapping_or_empty(status_payload),
            quota_payload=_mapping_or_empty(quota_payload),
            run_history_goal=_project_run_history_goal(_mapping_or_empty(run_history_goal)),
            review_packet=_mapping_or_empty(review_packet),
            artifacts=list(artifacts) if artifacts else [],
            active_leases=list(active_leases) if active_leases else [],
            generated_at=generated_at,
            observation=observation,
            coordination_authority=coordination_authority,
        )
    )

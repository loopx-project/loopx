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


def _plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(entry) for entry in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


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
                run_history_goal=run_history_goal,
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
    return _as_list_of_dicts(_call_policy("recent_events", run_history_goal=run_history_goal))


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
            status_item=_mapping_or_empty(status_item),
            status_payload=_mapping_or_empty(status_payload),
            quota_payload=_mapping_or_empty(quota_payload),
            run_history_goal=_mapping_or_empty(run_history_goal),
            review_packet=_mapping_or_empty(review_packet),
            artifacts=list(artifacts) if artifacts else [],
            active_leases=list(active_leases) if active_leases else [],
            generated_at=generated_at,
            observation=observation,
            coordination_authority=coordination_authority,
        )
    )

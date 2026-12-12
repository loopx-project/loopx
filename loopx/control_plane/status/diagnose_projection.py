"""Python adapter delegating ``loopx diagnose`` signal projection to TypeScript."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from ..effect_runtime import effect_runtime_result


def _as_mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _as_items(value: object) -> Sequence[object]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return value
    return ()


def _plain_json(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _plain_json(entry) for key, entry in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return [_plain_json(entry) for entry in value]
    if isinstance(value, (bytes, bytearray)):
        return None
    return str(value)


def _call_policy(operation: str, **params: object) -> object:
    response = effect_runtime_result(
        "status.diagnose_projection.policy",
        {"operation": operation, **{key: _plain_json(value) for key, value in params.items()}},
    )
    if not isinstance(response, Mapping):
        raise RuntimeError("TypeScript status.diagnose_projection.policy returned invalid payload")
    return response.get("result")


def _as_dict_result(value: object) -> dict[str, object]:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _compact_text_signals(value: object, *, limit: int = 3) -> dict[str, object]:
    return _as_dict_result(_call_policy("compact_text_signals", value=value, limit=limit))


def _first_text(summary: Mapping[str, object]) -> str | None:
    return _as_opt_str(_call_policy("first_text", summary=summary))


def _first_agent_todo_text(quota: Mapping[str, object], summary: Mapping[str, object]) -> str | None:
    return _as_opt_str(_call_policy("first_agent_todo_text", quota=quota, summary=summary))


def _open_count(summary: Mapping[str, object]) -> int:
    result = _call_policy("open_count", summary=summary)
    return result if isinstance(result, int) and not isinstance(result, bool) else 0


def _attention_items(status_payload: Mapping[str, object]) -> list[Mapping[str, object]]:
    result = _call_policy("attention_items", status_payload=status_payload)
    return [item for item in result if isinstance(item, Mapping)] if isinstance(result, list) else []


def _select_attention_item(
    status_payload: Mapping[str, object],
    *,
    goal_id: str | None,
) -> Mapping[str, object] | None:
    result = _call_policy("select_attention_item", status_payload=status_payload, goal_id=goal_id)
    return result if isinstance(result, Mapping) else None


def _goal_ids_from_items(items: Sequence[Mapping[str, object]], *, limit: int) -> list[str]:
    result = _call_policy("goal_ids_from_items", items=items, limit=limit)
    return [str(entry) for entry in result] if isinstance(result, list) else []


def _goal_ids_for_packet(
    status_payload: Mapping[str, object],
    *,
    goal_id: str | None,
    limit: int,
) -> list[str]:
    result = _call_policy(
        "goal_ids_for_packet",
        status_payload=status_payload,
        goal_id=goal_id,
        limit=limit,
    )
    return [str(entry) for entry in result] if isinstance(result, list) else []


def _unregistered_goal_ids(status_payload: Mapping[str, object]) -> set[str]:
    result = _call_policy("unregistered_goal_ids", status_payload=status_payload)
    return {str(entry) for entry in result} if isinstance(result, list) else set()


def _todo_summary(
    quota: Mapping[str, object],
    item: Mapping[str, object],
    *,
    role: str,
) -> Mapping[str, object]:
    return _as_dict_result(_call_policy("todo_summary", quota=quota, item=item, role=role))


def _interaction_user_required(quota: Mapping[str, object]) -> bool:
    return bool(_call_policy("interaction_user_required", quota=quota))


def _quota_user_action_required(quota: Mapping[str, object]) -> bool:
    return bool(_call_policy("quota_user_action_required", quota=quota))


def _quota_user_open_count(quota: Mapping[str, object]) -> int:
    result = _call_policy("quota_user_open_count", quota=quota)
    return result if isinstance(result, int) and not isinstance(result, bool) else 0


def _machine_signal(
    *,
    status_payload: Mapping[str, object],
    item: Mapping[str, object] | None,
    quota: Mapping[str, object],
) -> str:
    return str(
        _call_policy("machine_signal", status_payload=status_payload, item=item, quota=quota)
    )


def _first_user_question(quota: Mapping[str, object], item: Mapping[str, object]) -> str | None:
    return _as_opt_str(_call_policy("first_user_question", quota=quota, item=item))


def _compact_scheduler_hint(scheduler_hint: Mapping[str, object]) -> dict[str, object]:
    """Summarize scheduler-cadence hints without mutating source dictionaries."""
    return _as_dict_result(_call_policy("compact_scheduler_hint", scheduler_hint=scheduler_hint))


def _compact_quota_signals(quota: Mapping[str, object]) -> dict[str, object]:
    return _as_dict_result(_call_policy("compact_quota_signals", quota=quota))


def _compact_interaction_contract(contract: Mapping[str, object]) -> dict[str, object]:
    return _as_dict_result(_call_policy("compact_interaction_contract", contract=contract))


def _goal_list_view(packet: dict[str, object], *, selected: bool) -> dict[str, object]:
    """Avoid repeating the selected work's source-read plan in the overview."""
    if not selected:
        return packet
    return _as_dict_result(_call_policy("goal_list_view", packet=packet, selected=selected))

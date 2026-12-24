"""Pure signal compaction and machine-signal classification facade for ``loopx diagnose``.

Signal compaction, scoped contract-health isolation, machine-signal
classification, scheduler-hint summarization, and goal overview projection are
single-owned by ``diagnose_projection_policy.ts`` under
``status.diagnose_projection.project``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from enum import Enum

from ..effect_runtime import effect_runtime_projection_result
from ..goals.contract_health import CONTRACT_ERROR_DIAGNOSTIC_SCHEMA_VERSION

SYNTHETIC_CONTRACT_GOAL_ID = "loopx-contract"

_POLICY_METHOD = "status.diagnose_projection.project"
_REQUEST_SCHEMA = "diagnose_projection_policy_request_v0"
_RESULT_SCHEMA = "diagnose_projection_policy_result_v0"


def _as_mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _as_items(value: object) -> Sequence[object]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return value
    return ()


def _wire_json(value: object) -> object:
    value_type = type(value)
    if value_type is str or value_type is int or value_type is bool or value is None:
        return value
    if value_type is float:
        return value if math.isfinite(value) else str(value)
    if value_type is dict:
        return {
            key if type(key) is str else str(key): _wire_json(entry)
            for key, entry in value.items()
        }
    if value_type is list or value_type is tuple:
        return [_wire_json(entry) for entry in value]
    if isinstance(value, Mapping):
        return {str(key): _wire_json(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [_wire_json(entry) for entry in value]
    if isinstance(value, (set, frozenset)):
        items = [_wire_json(entry) for entry in value]
        return sorted(items, key=lambda item: (type(item).__name__, str(item)))
    raw = value.value if isinstance(value, Enum) else value
    if raw is None or isinstance(raw, (bool, int, float, str)):
        return str(raw) if isinstance(raw, float) and not math.isfinite(raw) else raw
    return str(raw)


def _invoke_policy(operation: str, payload: dict[str, object]) -> dict[str, object]:
    response = effect_runtime_projection_result(
        _POLICY_METHOD,
        {"schema_version": _REQUEST_SCHEMA, "operation": operation, **payload},
    )
    if not isinstance(response, dict) or response.get("schema_version") != _RESULT_SCHEMA:
        raise RuntimeError("Invalid TypeScript diagnose projection policy response")
    return response


def _expect_dict(response: dict[str, object], key: str, op: str) -> dict[str, object]:
    value = response.get(key)
    if not isinstance(value, dict):
        raise RuntimeError(f"Invalid TypeScript {op} response")
    return value


def _expect_opt_str(response: dict[str, object], key: str, op: str) -> str | None:
    value = response.get(key)
    if value is not None and not isinstance(value, str):
        raise RuntimeError(f"Invalid TypeScript {op} response")
    return value


def _expect_int(response: dict[str, object], key: str, op: str) -> int:
    value = response.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise RuntimeError(f"Invalid TypeScript {op} response")
    return value


def _expect_bool(response: dict[str, object], key: str, op: str) -> bool:
    value = response.get(key)
    if not isinstance(value, bool):
        raise RuntimeError(f"Invalid TypeScript {op} response")
    return value


def _expect_str_list(response: dict[str, object], key: str, op: str) -> list[str]:
    value = response.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RuntimeError(f"Invalid TypeScript {op} response")
    return value


def _compact_text_signals(value: object, *, limit: int = 3) -> dict[str, object]:
    resp = _invoke_policy(
        "compact_text_signals",
        {"value": _wire_json(list(_as_items(value))), "limit": limit},
    )
    return _expect_dict(resp, "signals", "compact_text_signals")


def _first_text(summary: Mapping[str, object]) -> str | None:
    resp = _invoke_policy("first_text", {"summary": _wire_json(summary)})
    return _expect_opt_str(resp, "text", "first_text")


def _first_agent_todo_text(
    quota: Mapping[str, object], summary: Mapping[str, object]
) -> str | None:
    resp = _invoke_policy(
        "first_agent_todo_text",
        {"quota": _wire_json(quota), "summary": _wire_json(summary)},
    )
    return _expect_opt_str(resp, "text", "first_agent_todo_text")


def _open_count(summary: Mapping[str, object]) -> int:
    resp = _invoke_policy("open_count", {"summary": _wire_json(summary)})
    return _expect_int(resp, "count", "open_count")


def _attention_items(status_payload: Mapping[str, object]) -> list[Mapping[str, object]]:
    raw = _invoke_policy(
        "attention_items", {"status_payload": _wire_json(status_payload)}
    ).get("items")
    if not isinstance(raw, list) or not all(isinstance(entry, dict) for entry in raw):
        raise RuntimeError("Invalid TypeScript attention_items response")
    return [entry for entry in raw if isinstance(entry, Mapping)]


def _select_attention_item(
    status_payload: Mapping[str, object], *, goal_id: str | None
) -> Mapping[str, object] | None:
    item = _invoke_policy(
        "select_attention_item",
        {"status_payload": _wire_json(status_payload), "goal_id": goal_id},
    ).get("item")
    if item is not None and not isinstance(item, dict):
        raise RuntimeError("Invalid TypeScript select_attention_item response")
    return item


def _goal_ids_from_items(
    items: Sequence[Mapping[str, object]], *, limit: int
) -> list[str]:
    resp = _invoke_policy(
        "goal_ids_from_items", {"items": _wire_json(list(items)), "limit": limit}
    )
    return _expect_str_list(resp, "goal_ids", "goal_ids_from_items")


def _goal_ids_for_packet(
    status_payload: Mapping[str, object], *, goal_id: str | None, limit: int
) -> list[str]:
    resp = _invoke_policy(
        "goal_ids_for_packet",
        {
            "status_payload": _wire_json(status_payload),
            "goal_id": goal_id,
            "limit": limit,
        },
    )
    return _expect_str_list(resp, "goal_ids", "goal_ids_for_packet")


def _registered_goal_ids(status_payload: Mapping[str, object]) -> set[str]:
    resp = _invoke_policy(
        "registered_goal_ids", {"status_payload": _wire_json(status_payload)}
    )
    return set(_expect_str_list(resp, "goal_ids", "registered_goal_ids"))


def _is_synthetic_contract_item(item: Mapping[str, object] | None) -> bool:
    resp = _invoke_policy(
        "is_synthetic_contract_item",
        {"item": _wire_json(item) if item is not None else None},
    )
    return _expect_bool(resp, "synthetic", "is_synthetic_contract_item")


def _synthetic_contract_mask(items: Sequence[Mapping[str, object]]) -> list[bool]:
    """Classify a page in order without transmitting the embedded Quota or Todo data."""
    if not items:
        return []
    identities = [{"goal_id": item.get("goal_id"), "source": item.get("source")} for item in items]
    mask = _invoke_policy("synthetic_contract_mask", {"items": _wire_json(identities)}).get("synthetic")
    if not isinstance(mask, list) or len(mask) != len(items) or not all(isinstance(flag, bool) for flag in mask):
        raise RuntimeError("Invalid TypeScript synthetic_contract_mask response")
    return mask


def _attention_packet_key(item: Mapping[str, object] | None) -> tuple[bool, str] | None:
    key = _invoke_policy(
        "attention_packet_key",
        {"item": _wire_json(item) if item is not None else None},
    ).get("key")
    if key is None:
        return None
    if (
        isinstance(key, list)
        and len(key) == 2
        and isinstance(key[0], bool)
        and isinstance(key[1], str)
    ):
        return (key[0], key[1])
    raise RuntimeError("Invalid TypeScript attention_packet_key response")


def _scoped_contract_failed_goal_ids(
    status_payload: Mapping[str, object],
) -> set[str] | None:
    """Return failing registered goal IDs when status failure is strictly per-goal."""
    resp = _invoke_policy(
        "scoped_contract_failed_goal_ids",
        {
            "status_payload": _wire_json(status_payload),
            "contract_error_diagnostic_schema_version": CONTRACT_ERROR_DIAGNOSTIC_SCHEMA_VERSION,
        },
    )
    if resp.get("goal_ids") is None:
        return None
    return set(_expect_str_list(resp, "goal_ids", "scoped_contract_failed_goal_ids"))


def _unregistered_goal_ids(status_payload: Mapping[str, object]) -> set[str]:
    resp = _invoke_policy(
        "unregistered_goal_ids", {"status_payload": _wire_json(status_payload)}
    )
    return set(_expect_str_list(resp, "goal_ids", "unregistered_goal_ids"))


def _todo_summary(
    quota: Mapping[str, object], item: Mapping[str, object], *, role: str
) -> Mapping[str, object]:
    resp = _invoke_policy(
        "todo_summary",
        {"quota": _wire_json(quota), "item": _wire_json(item), "role": role},
    )
    return _expect_dict(resp, "summary", "todo_summary")


def _interaction_user_required(quota: Mapping[str, object]) -> bool:
    resp = _invoke_policy("interaction_user_required", {"quota": _wire_json(quota)})
    return _expect_bool(resp, "required", "interaction_user_required")


def _quota_user_action_required(quota: Mapping[str, object]) -> bool:
    resp = _invoke_policy("quota_user_action_required", {"quota": _wire_json(quota)})
    return _expect_bool(resp, "required", "quota_user_action_required")


def _quota_user_open_count(quota: Mapping[str, object]) -> int:
    resp = _invoke_policy("quota_user_open_count", {"quota": _wire_json(quota)})
    return _expect_int(resp, "count", "quota_user_open_count")


def _machine_signal(
    *,
    status_payload: Mapping[str, object],
    item: Mapping[str, object] | None,
    quota: Mapping[str, object],
) -> str:
    signal = _invoke_policy(
        "machine_signal",
        {
            "status_payload": _wire_json(status_payload),
            "item": _wire_json(item) if item is not None else None,
            "quota": _wire_json(quota),
            "contract_error_diagnostic_schema_version": CONTRACT_ERROR_DIAGNOSTIC_SCHEMA_VERSION,
        },
    ).get("signal")
    if not isinstance(signal, str):
        raise RuntimeError("Invalid TypeScript machine_signal response")
    return signal


def _first_user_question(
    quota: Mapping[str, object], item: Mapping[str, object]
) -> str | None:
    resp = _invoke_policy(
        "first_user_question",
        {"quota": _wire_json(quota), "item": _wire_json(item)},
    )
    return _expect_opt_str(resp, "question", "first_user_question")


def _compact_scheduler_hint(scheduler_hint: Mapping[str, object]) -> dict[str, object]:
    """Summarize scheduler-cadence hints without mutating source dictionaries."""
    if not scheduler_hint:
        return {}
    resp = _invoke_policy(
        "compact_scheduler_hint", {"scheduler_hint": _wire_json(scheduler_hint)}
    )
    return _expect_dict(resp, "scheduler_hint", "compact_scheduler_hint")


def _compact_quota_signals(quota: Mapping[str, object]) -> dict[str, object]:
    resp = _invoke_policy("compact_quota_signals", {"quota": _wire_json(quota)})
    return _expect_dict(resp, "signals", "compact_quota_signals")


def _compact_interaction_contract(contract: Mapping[str, object]) -> dict[str, object]:
    resp = _invoke_policy(
        "compact_interaction_contract", {"contract": _wire_json(contract)}
    )
    return _expect_dict(resp, "contract", "compact_interaction_contract")


def _goal_list_view(packet: dict[str, object], *, selected: bool) -> dict[str, object]:
    """Avoid repeating the selected work's source-read plan in the overview."""
    if not selected:
        return packet
    resp = _invoke_policy(
        "goal_list_view", {"packet": _wire_json(packet), "selected": True}
    )
    return _expect_dict(resp, "packet", "goal_list_view")

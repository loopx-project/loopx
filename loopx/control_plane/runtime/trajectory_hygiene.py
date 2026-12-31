from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any, cast

from ..effect_runtime import effect_runtime_result

RUNTIME_TRAJECTORY_HYGIENE_METHOD = "runtime.trajectory_hygiene.project"
RUNTIME_TRAJECTORY_HYGIENE_REQUEST_SCHEMA = "runtime_trajectory_hygiene_request_v0"
RUNTIME_TRAJECTORY_HYGIENE_RESULT_SCHEMA = "runtime_trajectory_hygiene_result_v0"

TRAJECTORY_HYGIENE_SCHEMA_VERSION = "trajectory_hygiene_summary_v0"
CONTROLLER_CLASSIFICATION_PREFIXES = ("quota_",)
CONTROLLER_CLASSIFICATIONS = {
    "state_refreshed",
}


def _wire_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_wire_value(item) for item in value]
    return value


def _call_policy(operation: str, payload: dict[str, Any]) -> Any:
    response = effect_runtime_result(
        RUNTIME_TRAJECTORY_HYGIENE_METHOD,
        {
            "schema_version": RUNTIME_TRAJECTORY_HYGIENE_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != RUNTIME_TRAJECTORY_HYGIENE_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "TypeScript runtime.trajectory_hygiene.project returned an invalid response"
        )
    return response.get("result")


def compact_history_event_channel(run: Mapping[str, Any]) -> str:
    """Classify one public-safe compact history row without reading run artifacts."""
    return cast(str, _call_policy("classify_channel", {"run": _wire_value(run)}))


def build_trajectory_hygiene_summary(history: Mapping[str, Any]) -> dict[str, Any]:
    """Build training-hygiene proxies from compact history metadata only.

    It measures controller density and attribution gaps so
    maintainers can decide whether a separate learning projection is warranted.
    """
    return cast(dict[str, Any], _call_policy("build_summary", {"history": _wire_value(history)}))

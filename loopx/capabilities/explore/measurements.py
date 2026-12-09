"""Transport for Explore's TypeScript-owned quantitative result codec."""
from __future__ import annotations

from functools import lru_cache
import json
from typing import Any, cast

from ...control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ...control_plane.runtime.public_safety import validate_public_safe_value

_UNSET = object()


def _request_normalization(request: dict[str, Any]) -> dict[str, Any]:
    try:
        return effect_runtime_result("explore.measurements.normalize", request)
    except EffectRuntimeRejected as exc:
        # Preserve the result-log reader's invalid-source contract. Runtime
        # unavailability still propagates separately from malformed evidence.
        raise ValueError(str(exc)) from exc


@lru_cache(maxsize=512)
def _normalize(encoded: str) -> str:
    result = _request_normalization(json.loads(encoded))
    return json.dumps(result["measurements"], sort_keys=True, allow_nan=False)


def normalize_measurements(value: Any, *, measurement_context: Any = _UNSET, execution_observation: Any = _UNSET) -> list[dict[str, Any]]:
    validate_public_safe_value(value, path="measurements")
    request = {"measurements": value}
    if measurement_context is not _UNSET:
        validate_public_safe_value(measurement_context, path="measurement_context")
        request["measurement_context"] = measurement_context
    if execution_observation is not _UNSET:
        validate_public_safe_value(execution_observation, path="execution_observation")
        request["execution_observation"] = execution_observation
    return cast(list[dict[str, Any]], json.loads(_normalize(json.dumps(request, sort_keys=True, allow_nan=False))))


@lru_cache(maxsize=8)
def _normalize_persisted_groups(encoded: str) -> str:
    # Cache exact inputs from the bounded recent log read. This preserves the
    # single-row codec's warm-read behavior without retaining a mutable payload.
    request = json.loads(encoded)
    result = _request_normalization(request).get("measurement_groups")
    if (not isinstance(result, list) or len(result) != len(request["measurement_groups"])
            or any(not isinstance(row, list) for row in result)):
        raise RuntimeError("Explore measurement codec returned an incomplete batch")
    return json.dumps(result, sort_keys=True, allow_nan=False)


def normalize_persisted_measurement_groups(groups: list[object]) -> list[list[dict[str, object]]]:
    """Validate the recent log window's structural groups in one typed request."""
    if not groups:
        return []
    validate_public_safe_value(groups, path="measurement_groups")
    request = json.dumps({"measurement_groups": groups}, sort_keys=True, allow_nan=False)
    return cast(list[list[dict[str, object]]], json.loads(_normalize_persisted_groups(request)))

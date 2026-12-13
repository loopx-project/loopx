"""Python facade for TypeScript-owned `review_batch_v0` composition and binding."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result

REQUEST_SCHEMA = "review_batch_request_v0"
BATCH_SCHEMA = "review_batch_v0"
DECISIONS_SCHEMA = "review_batch_decisions_v0"
DECISION_RECEIPT_SCHEMA = "review_batch_decision_receipt_v0"


def _plain_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(entry) for key, entry in value.items()}
    if isinstance(value, list):
        return [_plain_json(entry) for entry in value]
    return value


def _call_policy(operation: str, **params: object) -> dict[str, Any]:
    try:
        response = effect_runtime_result(
            "handoff.review_batch.policy",
            {"operation": operation, **{key: _plain_json(value) for key, value in params.items()}},
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(response, Mapping) or not isinstance(response.get("result"), Mapping):
        raise RuntimeError("TypeScript handoff.review_batch.policy returned invalid payload")
    return dict(response["result"])


def build_review_batch(request: Mapping[str, Any]) -> dict[str, Any]:
    """Compose one deterministic, provider-neutral review batch."""
    return _call_policy("build_review_batch", request=request)


def bind_review_batch_decisions(
    batch: Mapping[str, Any],
    decisions: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate decisions against exact batch and candidate digests without effects."""
    return _call_policy("bind_review_batch_decisions", batch=batch, decisions=decisions)

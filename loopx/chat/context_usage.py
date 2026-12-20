"""Normalize provider-reported context/cache usage for the Chat session record.

The ring shows how full the agent's context window is and what the latest
request spent on input, cache reads and output. Every number here is a
truthful projection of a provider report: a field the provider did not report
stays ``None``. We never substitute zeroes or estimates for missing facts.

The canonical shape is intentionally flat and JSON-friendly so it can live on
``session["latest_context_usage"]`` and be projected as ``session.context_usage``
without leaking provider-specific naming.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: The six bounded fields persisted on the session record and served to Web.
CONTEXT_USAGE_FIELDS: tuple[str, ...] = (
    "context_tokens",
    "context_window",
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "total_tokens",
)

#: Token counts are bounded like every other Core token observation.
_MAX_TOKEN_COUNT = 2**53 - 1


def token_count(value: Any) -> int | None:
    """Return a non-negative integer token count, or ``None`` when unreported.

    ``bool`` is rejected even though it is an ``int`` subclass; a boolean is
    never a token count. Integral floats are accepted because JSON decoders can
    surface them, but fractional values are not counts.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        count = value
    elif isinstance(value, float) and value.is_integer():
        count = int(value)
    else:
        return None
    if count < 0 or count > _MAX_TOKEN_COUNT:
        return None
    return count


def build_context_usage(**values: Any) -> dict[str, int | None]:
    """Build the canonical six-field dict, preserving unreported fields as None."""
    return {field: token_count(values.get(field)) for field in CONTEXT_USAGE_FIELDS}


def coerce_context_usage(value: Any) -> dict[str, int | None] | None:
    """Validate an already-shaped mapping (e.g. a stored record) into canonical form.

    Returns ``None`` for a non-mapping value. Unknown keys are ignored and missing
    canonical fields become ``None``; malformed numbers are dropped rather than
    trusted.
    """
    if not isinstance(value, Mapping):
        return None
    return build_context_usage(**{field: value.get(field) for field in CONTEXT_USAGE_FIELDS})


def context_usage_has_data(context_usage: Mapping[str, Any] | None) -> bool:
    """Whether at least one canonical field carries a real number."""
    return bool(context_usage) and any(
        token_count(context_usage.get(field)) is not None for field in CONTEXT_USAGE_FIELDS
    )


def project_context_usage(value: Any) -> dict[str, int | None] | None:
    """Validate a stored reading for the public JSON projection.

    Returns the canonical mapping only when it carries at least one real
    measurement; an all-unknown reading projects as absent so legacy/empty
    sessions stay uncluttered.
    """
    normalized = coerce_context_usage(value)
    if normalized is None or not context_usage_has_data(normalized):
        return None
    return normalized


def codex_context_usage_event(token_usage: Any) -> dict[str, int | None] | None:
    """Return a Codex reading ready to emit, or ``None`` when it has no data."""
    normalized = context_usage_from_codex_token_usage(token_usage)
    if normalized is None or not context_usage_has_data(normalized):
        return None
    return normalized


def record_context_usage(store: Any, session_id: str, value: Any) -> dict[str, Any]:
    """Persist the latest reading on a session without bumping lifecycle metadata.

    Telemetry-only updates must not advance ``updated_at`` or disturb turn
    ordering; identical readings skip the rewrite so frequent tokenUsage
    notifications stay cheap. Lives here so the 2000-line ``store.py`` hotspot
    stays within its metric budget.
    """
    normalized = coerce_context_usage(value)
    if normalized is None:
        raise ValueError("unsupported chat session context usage")
    # Lazy import: store imports this module only inside its projection/method.
    from .store import _atomic_write_json

    with store._locked_session_path(session_id, "record_context_usage") as path:
        payload = store.load_session(session_id)
        if payload is None:
            raise KeyError("chat session was not found")
        if payload.get("latest_context_usage") == normalized:
            return payload
        payload["latest_context_usage"] = normalized
        _atomic_write_json(path, payload, preserve_mode=True)
        return payload


def _oar_token_totals(usage: Any) -> Mapping[str, Any]:
    """Resolve OAR's ``SessionUsage``/``TokenTotals`` wrapper to one totals mapping."""
    if not isinstance(usage, Mapping):
        return {}
    # Current OAR: SessionUsage.total is a TokenTotals. Older/alternate shapes
    # nest the same counters under ``tokens`` or hand back TokenTotals directly.
    for key in ("total", "tokens"):
        nested = usage.get(key)
        if isinstance(nested, Mapping):
            return nested
    return usage


def context_usage_from_oar_result(result: Any) -> dict[str, int | None] | None:
    """Project one OAR prompt/turn result (``serializePromptRun``) to canonical usage.

    The OAR hub publishes ``context_usage`` as ``{tokens, contextWindow, percent}``
    and ``usage`` as a ``SessionUsage`` whose ``total`` is ``{input, output,
    cacheRead, ...}``. Returns ``None`` when the result carries neither report so
    callers can preserve the previous reading on older hosts.
    """
    if not isinstance(result, Mapping):
        return None
    context = result.get("context_usage")
    usage = result.get("usage")
    if not isinstance(context, Mapping) and not isinstance(usage, Mapping):
        return None
    context = context if isinstance(context, Mapping) else {}
    totals = _oar_token_totals(usage)
    return build_context_usage(
        context_tokens=context.get("tokens"),
        context_window=context.get("contextWindow", context.get("context_window")),
        input_tokens=totals.get("input_tokens", totals.get("input")),
        cached_input_tokens=totals.get(
            "cached_input_tokens",
            totals.get("cacheRead", totals.get("cachedInputTokens")),
        ),
        output_tokens=totals.get("output_tokens", totals.get("output")),
        total_tokens=totals.get("total_tokens", totals.get("totalTokens")),
    )


def context_usage_from_codex_token_usage(token_usage: Any) -> dict[str, int | None] | None:
    """Project a Codex app-server ``thread/tokenUsage/updated`` payload.

    The latest request is ``tokenUsage.last`` (``totalTokens`` is the occupied
    context for that request, matching ``codex_task_fold``) and the window is
    ``tokenUsage.modelContextWindow``. Returns ``None`` for a non-mapping event.
    """
    if not isinstance(token_usage, Mapping):
        return None
    last = token_usage.get("last")
    last = last if isinstance(last, Mapping) else {}
    return build_context_usage(
        context_tokens=last.get("totalTokens", last.get("total_tokens")),
        context_window=token_usage.get("modelContextWindow", token_usage.get("model_context_window")),
        input_tokens=last.get("inputTokens", last.get("input_tokens")),
        cached_input_tokens=last.get("cachedInputTokens", last.get("cached_input_tokens")),
        output_tokens=last.get("outputTokens", last.get("output_tokens")),
        total_tokens=last.get("totalTokens", last.get("total_tokens")),
    )

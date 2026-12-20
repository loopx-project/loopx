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

#: The bounded token fields persisted on the session record and served to Web.
CONTEXT_USAGE_FIELDS: tuple[str, ...] = (
    "context_tokens",
    "context_window",
    "input_tokens",
    "cached_input_tokens",
    "cache_write_tokens",
    "output_tokens",
    "total_tokens",
)

#: Whether the token split describes one request or a session-cumulative total.
USAGE_SCOPE_REQUEST = "request"
USAGE_SCOPE_SESSION = "session"
USAGE_SCOPES: tuple[str, ...] = (USAGE_SCOPE_REQUEST, USAGE_SCOPE_SESSION)

#: Token counts are bounded like every other Core token observation.
_MAX_TOKEN_COUNT = 2**53 - 1


def _first_present(mapping: Mapping[str, Any], *keys: str) -> Any:
    """Return the first value under ``keys`` that is not ``None``.

    Unlike ``mapping.get(k1, mapping.get(k2))`` this keeps falling back when an
    explicit key is present with a null value; providers routinely send
    ``{"modelContextWindow": None, "model_context_window": 200000}``.
    """
    for key in keys:
        value = mapping.get(key)
        if value is not None:
            return value
    return None


def _usage_scope(value: Any) -> str | None:
    return value if value in USAGE_SCOPES else None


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


def build_context_usage(**values: Any) -> dict[str, Any]:
    """Build the canonical token dict, preserving unreported fields as None.

    An optional ``usage_scope`` (``"request"``/``"session"``) is carried only
    when a caller explicitly supplies a valid value; legacy records without it
    stay scope-less and the client treats them as request-scoped.
    """
    built: dict[str, Any] = {field: token_count(values.get(field)) for field in CONTEXT_USAGE_FIELDS}
    scope = _usage_scope(values.get("usage_scope"))
    if scope is not None:
        built["usage_scope"] = scope
    return built


def coerce_context_usage(value: Any) -> dict[str, Any] | None:
    """Validate an already-shaped mapping (e.g. a stored record) into canonical form.

    Returns ``None`` for a non-mapping value. Unknown keys are ignored and missing
    canonical fields become ``None``; malformed numbers are dropped rather than
    trusted. A valid ``usage_scope`` is preserved.
    """
    if not isinstance(value, Mapping):
        return None
    fields = {field: value.get(field) for field in CONTEXT_USAGE_FIELDS}
    fields["usage_scope"] = value.get("usage_scope")
    return build_context_usage(**fields)


def context_usage_has_data(context_usage: Mapping[str, Any] | None) -> bool:
    """Whether at least one canonical field carries a real number."""
    return bool(context_usage) and any(
        token_count(context_usage.get(field)) is not None for field in CONTEXT_USAGE_FIELDS
    )


def project_context_usage(value: Any) -> dict[str, Any] | None:
    """Validate a stored reading for the public JSON projection.

    Returns the canonical mapping only when it carries at least one real
    measurement; an all-unknown reading projects as absent so legacy/empty
    sessions stay uncluttered.
    """
    normalized = coerce_context_usage(value)
    if normalized is None or not context_usage_has_data(normalized):
        return None
    return normalized


def codex_context_usage_event(token_usage: Any) -> dict[str, Any] | None:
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


def context_usage_from_oar_result(result: Any) -> dict[str, Any] | None:
    """Project one OAR prompt/turn result (``serializePromptRun``) to canonical usage.

    The OAR hub publishes ``context_usage`` as ``{tokens, contextWindow, percent}``
    (the live occupied context, safe for the ring percentage) and ``usage`` as a
    ``SessionUsage`` whose ``total`` is a *session-cumulative* ``TokenTotals``
    (``input`` is gross and already includes ``cacheRead`` and ``cacheWrite``).
    The token split is therefore tagged ``usage_scope="session"`` so the UI labels
    it 会话累计 / Session total instead of "last request". Every reported counter
    is carried, including ``cache_write_tokens``; missing counters stay ``None``.
    Returns ``None`` when the result carries neither report so callers can preserve
    the previous reading on older hosts.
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
        usage_scope=USAGE_SCOPE_SESSION,
        context_tokens=_first_present(context, "tokens", "context_tokens"),
        context_window=_first_present(context, "contextWindow", "context_window"),
        input_tokens=_first_present(totals, "input_tokens", "input"),
        cached_input_tokens=_first_present(
            totals,
            "cached_input_tokens",
            "cacheRead",
            "cachedInputTokens",
            "cache_read_input_tokens",
            "cacheReadTokens",
        ),
        cache_write_tokens=_first_present(
            totals,
            "cache_write_tokens",
            "cacheWriteTokens",
            "cacheWrite",
            "cache_write_input_tokens",
            "cache_creation_input_tokens",
        ),
        output_tokens=_first_present(totals, "output_tokens", "output"),
        total_tokens=_first_present(totals, "total_tokens", "totalTokens"),
    )


def context_usage_from_codex_token_usage(token_usage: Any) -> dict[str, Any] | None:
    """Project a Codex app-server ``thread/tokenUsage/updated`` payload.

    The latest request is ``tokenUsage.last`` (``totalTokens`` is the occupied
    context for that request, matching ``codex_task_fold``) and the window is
    ``tokenUsage.modelContextWindow``. Codex's protocol has no separate cache-write
    counter, so ``cache_write_tokens`` stays ``None`` rather than being invented.
    Returns ``None`` for a non-mapping event.
    """
    if not isinstance(token_usage, Mapping):
        return None
    last = token_usage.get("last")
    last = last if isinstance(last, Mapping) else {}
    return build_context_usage(
        usage_scope=USAGE_SCOPE_REQUEST,
        context_tokens=_first_present(last, "totalTokens", "total_tokens"),
        context_window=_first_present(
            token_usage, "modelContextWindow", "model_context_window",
        ),
        input_tokens=_first_present(last, "inputTokens", "input_tokens"),
        cached_input_tokens=_first_present(last, "cachedInputTokens", "cached_input_tokens"),
        cache_write_tokens=_first_present(
            last, "cacheWriteTokens", "cache_write_tokens", "cache_write_input_tokens",
        ),
        output_tokens=_first_present(last, "outputTokens", "output_tokens"),
        total_tokens=_first_present(last, "totalTokens", "total_tokens"),
    )

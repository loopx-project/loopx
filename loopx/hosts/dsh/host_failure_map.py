"""Map DeepSeek Harness execution failures to typed LoopX host failure kinds.

Native OAR failures carry a pre-classified ``failure_kind`` from
``loopx/control_plane/oar/error_mapping.ts``; the compact 4-tier fallback below
remains for custom ``--dsh-runner`` scripts and structured ``turn/end`` outcomes.
"""
from __future__ import annotations

from collections.abc import Mapping

from ..oar_client import OarHostError

_CODE_KINDS: dict[str, str] = {
    "aborted": "unknown",
    "auth": "auth_failed",
    "auth_failed": "auth_failed",
    "authentication_error": "auth_failed",
    "at_capacity": "provider_capacity",
    "context_window_exceeded": "contract_rejected",
    "contract_rejected": "contract_rejected",
    "empty_response": "transport_lost",
    "executor_timeout": "executor_timeout",
    "insufficient_balance": "quota_exhausted",
    "insufficient_capacity": "provider_capacity",
    "insufficient_quota": "quota_exhausted",
    "invalid_api_key": "auth_failed",
    "invalid_credential": "auth_failed",
    "invalid_request": "contract_rejected",
    "llm_stream_idle_timeout": "executor_timeout",
    "malformed_response": "contract_rejected",
    "missing_credential": "auth_failed",
    "model_at_capacity": "provider_capacity",
    "output_budget_exhausted": "output_budget_exhausted",
    "overloaded": "provider_overloaded",
    "overloaded_error": "provider_overloaded",
    "permission_denied": "auth_failed",
    "provider_capacity": "provider_capacity",
    "provider_overloaded": "provider_overloaded",
    "quota": "quota_exhausted",
    "quota_exceeded": "quota_exhausted",
    "quota_exhausted": "quota_exhausted",
    "rate_limit": "rate_limited",
    "rate_limit_exceeded": "rate_limited",
    "rate_limited": "rate_limited",
    "request_timeout": "executor_timeout",
    "request_extension": "contract_rejected",
    "server": "provider_overloaded",
    "server_overloaded": "provider_overloaded",
    "stream_closed": "contract_rejected",
    "timeout": "executor_timeout",
    "transport": "transport_lost",
    "transport_lost": "transport_lost",
    "unsupported_content": "contract_rejected",
    "unsupported_reasoning_effort": "contract_rejected",
}
_STATUS_KINDS = {
    401: "auth_failed", 402: "quota_exhausted", 403: "auth_failed",
    408: "executor_timeout", 429: "rate_limited", 503: "provider_overloaded",
}
_TYPE_NAME_KINDS = (
    ("sdkprotocol", "contract_rejected"), ("transportclosed", "transport_lost"),
    ("timeout", "executor_timeout"), ("connection", "transport_lost"),
    ("brokenpipe", "transport_lost"), ("protocolerror", "transport_lost"),
)
_MESSAGE_KINDS = (
    ("insufficient balance", "quota_exhausted"), ("at capacity", "provider_capacity"),
    ("insufficient capacity", "provider_capacity"), ("no capacity", "provider_capacity"),
    ("rate limit", "rate_limited"), ("too many requests", "rate_limited"),
    ("overloaded", "provider_overloaded"), ("timed out", "executor_timeout"),
    ("timeout", "executor_timeout"), ("connection reset", "transport_lost"),
    ("connection refused", "transport_lost"), ("connection aborted", "transport_lost"),
    ("connection error", "transport_lost"), ("unauthorized", "auth_failed"),
    ("invalid api key", "auth_failed"), ("authentication failed", "auth_failed"),
)
_STATUS_FIELDS = ("status_code", "status", "http_status", "http_status_code")
_CODE_FIELDS = ("code", "error_code", "errorCode")


def _meaningful(value: object) -> bool:
    if value is None or isinstance(value, bool):
        return False
    return bool(value.strip()) if isinstance(value, str) else isinstance(value, (int, float))


def _reduce(kinds: list[str]) -> str | None:
    if not kinds:
        return None
    distinct = set(kinds)
    return next(iter(distinct)) if len(distinct) == 1 else "unknown"


def _status_kind(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return "unknown"
    try:
        return _STATUS_KINDS.get(int(value), "unknown")
    except (TypeError, ValueError):
        return "unknown"


def _classify_signals(
    *, codes: list[object], statuses: list[object], type_names: list[str], messages: list[str],
) -> str:
    if codes:
        return _reduce([
            _CODE_KINDS.get(str(v).strip().lower().replace("-", "_").replace(" ", "_"), "unknown")
            for v in codes
        ]) or "unknown"
    if statuses:
        return _reduce([_status_kind(v) for v in statuses]) or "unknown"
    type_kinds: list[str] = []
    for name in type_names:
        lowered = name.lower()
        for pattern, kind in _TYPE_NAME_KINDS:
            if pattern in lowered:
                type_kinds.append(kind)
                break
    if reduced := _reduce(type_kinds):
        return reduced
    msg_kinds = [
        kind for msg in messages for pattern, kind in _MESSAGE_KINDS if pattern in msg.lower()
    ]
    return _reduce(msg_kinds) or "unknown"


def classify_dsh_failure(exc: BaseException) -> str:
    if isinstance(exc, OarHostError) and exc.failure_kind:
        return exc.failure_kind
    chain: list[BaseException] = []
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen and len(chain) < 4:
        chain.append(cur)
        seen.add(id(cur))
        cur = cur.__cause__ or cur.__context__
    codes: list[object] = []
    statuses: list[object] = []
    for err in chain:
        containers: list[object] = [err]
        for attr in ("response", "body", "error"):
            val = getattr(err, attr, None)
            if val is not None and not isinstance(val, BaseException):
                containers.append(val)
        for box in containers:
            if isinstance(box, Mapping):
                codes.extend(v for f in _CODE_FIELDS if _meaningful(v := box.get(f)))
                statuses.extend(v for f in _STATUS_FIELDS if _meaningful(v := box.get(f)))
            else:
                codes.extend(v for f in _CODE_FIELDS if _meaningful(v := getattr(box, f, None)))
                statuses.extend(v for f in _STATUS_FIELDS if _meaningful(v := getattr(box, f, None)))
    return _classify_signals(
        codes=codes, statuses=statuses,
        type_names=[type(err).__name__ for err in chain],
        messages=[str(err) for err in chain],
    )


def classify_dsh_terminal_reason(reason: Mapping[str, object]) -> str:
    containers: list[Mapping[str, object]] = [reason]
    frontier: list[Mapping[str, object]] = [reason]
    for _ in range(3):
        frontier = [v for box in frontier for v in box.values() if isinstance(v, Mapping)]
        if not frontier:
            break
        containers.extend(frontier)
    codes = [v for box in containers for f in _CODE_FIELDS if _meaningful(v := box.get(f))]
    statuses = [v for box in containers for f in _STATUS_FIELDS if _meaningful(v := box.get(f))]
    messages = [
        m for box in containers if isinstance(m := box.get("message"), str) and m.strip()
    ]
    return _classify_signals(codes=codes, statuses=statuses, type_names=[], messages=messages)

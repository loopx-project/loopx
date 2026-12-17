"""Typed, public-safe host failure and bounded retry records."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any

from .session_recovery import build_host_recovery_record, native_session_digest, require_host_recovery_kind


PRE_DISPATCH_RE_RAISED_LAUNCH_CODES = frozenset(
    {"goal_launch_not_allowed", "current_turn_selection_changed"}
)
HOST_FAILURE_SCHEMA_VERSION = "loopx_turn_host_failure_v0"
HOST_FAILURE_KINDS = frozenset(
    {
        "auth_failed",
        "contract_rejected",
        "executor_timeout",
        "output_budget_exhausted",
        "provider_capacity",
        "provider_overloaded",
        "quota_exhausted",
        "rate_limited",
        "session_missing",
        "transport_lost",
        "unknown",
    }
)
_NON_RETRYABLE_OUTER_ERROR_CODES = frozenset(
    {
        "interrupted",
        "oar_abort_unconfirmed",
        "oar_session_busy",
        "protocol_error",
    }
)
_CHAT_ERROR_CODE_FAILURE_KINDS: dict[str, str] = {
    "agent_endpoint_unavailable": "contract_rejected",
    "ark_ma_not_configured": "contract_rejected",
    "ark_ma_transport_not_configured": "contract_rejected",
    "hard_timeout": "executor_timeout",
    "idle_timeout": "executor_timeout",
    "native_goal_adapter_mismatch": "contract_rejected",
    "session_closed": "session_missing",
    "session_not_found": "session_missing",
    "transport_disconnected": "transport_lost",
}
_KNOWN_CHAT_ERROR_CODES = frozenset(
    HOST_FAILURE_KINDS
    | _NON_RETRYABLE_OUTER_ERROR_CODES
    | frozenset(_CHAT_ERROR_CODE_FAILURE_KINDS)
    | frozenset(
        {
            "ark_ma_empty_response",
            "ark_ma_session_error",
            "ark_ma_turn_failed",
            "host_gate",
            "runtime_error",
        }
    )
)
_ARK_MA_TERMINAL_ERROR_FAILURE_KINDS: dict[str, str] = {
    "auth_failed": "auth_failed",
    "authentication_error": "auth_failed",
    "bad_gateway": "provider_overloaded",
    "billing_error": "quota_exhausted",
    "capacity_exhausted": "provider_capacity",
    "deadline_exceeded": "executor_timeout",
    "forbidden": "auth_failed",
    "gateway_timeout": "executor_timeout",
    "insufficient_quota": "quota_exhausted",
    "internal_server_error": "provider_overloaded",
    "model_request_failed_error": "provider_overloaded",
    "overloaded_error": "provider_overloaded",
    "permission_error": "auth_failed",
    "provider_capacity": "provider_capacity",
    "provider_overloaded": "provider_overloaded",
    "quota_exhausted": "quota_exhausted",
    "rate_limit_error": "rate_limited",
    "rate_limited": "rate_limited",
    "request_timeout": "executor_timeout",
    "service_unavailable": "provider_overloaded",
    "session_closed": "session_missing",
    "session_not_found": "session_missing",
    "timeout_error": "executor_timeout",
    "too_many_requests": "rate_limited",
    "unauthorized": "auth_failed",
    "upstream_error": "provider_overloaded",
}
class BuiltInHostError(RuntimeError):
    """A public-safe built-in host failure classification."""

    def __init__(
        self,
        reason: str,
        *,
        failure_kind: str = "unknown",
        recovery_kind: str | None = None,
        native_session_id: str | None = None,
    ) -> None:
        if native_session_id is not None and recovery_kind is None:
            recovery_kind = "resume_session"
        if recovery_kind is not None:
            require_host_recovery_kind(recovery_kind)
        require_host_failure_kind(failure_kind)
        super().__init__(reason)
        self.reason = reason
        self.failure_kind = failure_kind
        self.recovery_kind = recovery_kind
        self.native_session_sha256 = native_session_digest(native_session_id) if native_session_id is not None else None


def bind_recovery_native_session(request: Mapping[str, Any], session_id: str | None) -> Mapping[str, Any]:
    """Check a saved native witness at launch and keep it out of the prompt."""
    session = request.get("session")
    if not isinstance(session, Mapping) or "native_session_sha256" not in session:
        return request
    if session_id is None or native_session_digest(session_id) != session["native_session_sha256"]:
        raise BuiltInHostError("failed_turn_native_session_binding_changed", failure_kind="contract_rejected")
    return without_recovery_native_session(request)


def without_recovery_native_session(request: Mapping[str, Any]) -> Mapping[str, Any]:
    """Project prompt input for adapters that select the session after rendering."""
    session = request.get("session")
    if not isinstance(session, Mapping) or "native_session_sha256" not in session:
        return request
    return {**request, "session": {field: value for field, value in session.items() if field != "native_session_sha256"}}


def require_host_failure_kind(value: str) -> str:
    if value not in HOST_FAILURE_KINDS:
        raise ValueError("unsupported built-in host failure kind")
    return value


def build_host_failure_record(kind: str, *, attempt: int) -> dict[str, Any]:
    """Transport a native classification to the existing typed policy owner.

    Native error construction and the Python integer API remain local. Retry
    hints grant no launch authority; journals retain their original attempts.
    """
    from ..effect_runtime import effect_runtime_result

    normalized_kind = require_host_failure_kind(kind)
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise ValueError("host failure attempt must be a positive integer")
    record = effect_runtime_result("host_failure.record", {
        "kind": normalized_kind, "attempt_text": format(Decimal(int(attempt)), "f"),
    })
    if not isinstance(record, dict):
        raise RuntimeError("Host failure policy record is unavailable")
    # Exact decimal transport avoids JSON rounding of historical Python ints.
    record["attempt"] = attempt
    return record


def normalize_host_failure_record(value: Any) -> dict[str, Any]:
    """Validate a record before it can influence controller recovery."""

    if not isinstance(value, Mapping):
        raise ValueError("host failure record must be one object")
    record = dict(value)
    if record.get("schema_version") != HOST_FAILURE_SCHEMA_VERSION:
        raise ValueError("host failure record has an unsupported schema")
    kind = require_host_failure_kind(str(record.get("kind") or ""))
    attempt = record.get("attempt")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise ValueError("host failure record has an invalid attempt")
    retryable = record.get("retryable")
    if not isinstance(retryable, bool):
        raise ValueError("host failure record has an invalid retryable marker")
    expected = build_host_failure_record(kind, attempt=attempt)
    if retryable is not expected["retryable"]:
        raise ValueError("host failure record retryability does not match its kind")
    if retryable:
        retry = record.get("retry")
        if not isinstance(retry, Mapping) or dict(retry) != expected["retry"]:
            raise ValueError("host failure record has an invalid retry policy")
    elif "retry" in record:
        raise ValueError("non-retryable host failure must not declare retry policy")
    if set(record) != set(expected):
        raise ValueError("host failure record contains unsupported fields")
    return expected


def host_failure_retry_available(record: Mapping[str, Any]) -> bool:
    """Automatic retry remains narrower than an explicit repaired retry."""
    from ..effect_runtime import effect_runtime_result

    normalized = normalize_host_failure_record(record)
    if normalized["retryable"] is not True:
        return False
    result = effect_runtime_result("host_failure.retry", {
        "failure": normalized, "retry_failed": True, "automatic_only": True,
    })
    if not isinstance(result, dict) or type(result.get("allowed")) is not bool:
        raise RuntimeError("Host retry decision is unavailable")
    return bool(result["allowed"])


def explicit_host_failure_retry_available(record: Mapping[str, Any], *, retry_failed: bool) -> bool:
    """Share the Turn Journal's explicit repair rule; no automatic retry change."""
    from ..effect_runtime import effect_runtime_result

    if type(retry_failed) is not bool:
        raise ValueError("Host retry requires an explicit retry intent")
    result = effect_runtime_result("host_failure.retry", {
        "failure": normalize_host_failure_record(record), "retry_failed": retry_failed,
    })
    if not isinstance(result, dict) or type(result.get("allowed")) is not bool:
        raise RuntimeError("Host retry decision is unavailable")
    return bool(result["allowed"])


def record_host_failure(
    journal: dict[str, Any],
    *,
    kind: str,
) -> None:
    journal["host_failure"] = build_host_failure_record(
        kind,
        attempt=int(journal["host_attempt_count"]),
    )


def record_failed_host_stage_journal(
    journal: dict[str, Any],
    *,
    reason: str,
    receipt: Mapping[str, Any],
    result_kind: str,
    failure_kind: str = "unknown",
    recovery_kind: str | None = None,
    native_session_sha256: str | None = None,
    persist_journal: Callable[[dict[str, Any]], None],
) -> None:
    """Settle and persist a failed host_execute Turn journal snapshot."""
    journal.update(
        status="failed",
        reason=reason,
        receipt=dict(receipt),
        completed_phases=[],
        result_kind=result_kind,
    )
    record_host_failure(journal, kind=failure_kind)
    if recovery_kind is not None:
        journal["host_recovery"] = build_host_recovery_record(
            recovery_kind, native_session_sha256=native_session_sha256,
        )
    else:
        journal.pop("host_recovery", None)
    persist_journal(journal)


def record_predispatch_launch_rejection(
    exc: BaseException,
    journal: dict[str, Any],
    *,
    reason: str,
    receipt: Mapping[str, Any],
    result_kind: str,
    native_session_sha256: str | None = None,
    persist_journal: Callable[[dict[str, Any]], None],
) -> None:
    """Settle journal for pre-dispatch launch rejection and stamp non-invoked effects."""
    record_failed_host_stage_journal(
        journal,
        reason=reason,
        receipt=receipt,
        result_kind=result_kind,
        failure_kind="contract_rejected",
        recovery_kind="resume_session" if native_session_sha256 is not None else None,
        native_session_sha256=native_session_sha256,
        persist_journal=persist_journal,
    )
    existing = getattr(exc, "execution_effects", None)
    setattr(
        exc,
        "execution_effects",
        {
            **(dict(existing) if isinstance(existing, Mapping) else {}),
            "host_invoked": False,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
    )


def project_host_failure(journal: Mapping[str, Any]) -> dict[str, Any]:
    failure = journal.get("host_failure")
    return (
        {"host_failure": normalize_host_failure_record(failure)}
        if isinstance(failure, Mapping)
        else {}
    )


def _causal_failure_kind(exc: BaseException) -> str | None:
    seen: set[int] = set()
    current: BaseException | None = exc
    for _ in range(4):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        candidate = getattr(current, "failure_kind", None)
        if isinstance(candidate, str) and candidate in HOST_FAILURE_KINDS and candidate != "unknown":
            return candidate
        next_exc = current.__cause__ if current.__cause__ is not None else current.__context__
        current = next_exc if isinstance(next_exc, BaseException) else None
    return None


def classify_host_runner_exception(exc: BaseException) -> tuple[str, str]:
    """Classify a host-runner exception into a public-safe (reason, failure_kind) pair."""
    if isinstance(exc, BuiltInHostError):
        return exc.reason, exc.failure_kind
    exc_name = type(exc).__name__
    raw_code = getattr(exc, "error_code", None)
    normalized_code = raw_code.strip().lower() if isinstance(raw_code, str) else ""
    safe_code = normalized_code if normalized_code in _KNOWN_CHAT_ERROR_CODES else None
    reason = f"{exc_name}:{safe_code}" if safe_code is not None else exc_name

    if safe_code in _NON_RETRYABLE_OUTER_ERROR_CODES:
        return reason, "unknown"

    if safe_code == "ark_ma_session_error":
        native_info = getattr(exc, "native_error_info", None)
        raw_terminal = (
            native_info.get("terminal_error_type")
            if isinstance(native_info, Mapping)
            else None
        )
        if isinstance(raw_terminal, str):
            terminal_token = raw_terminal.strip().lower()
            mapped_terminal = _ARK_MA_TERMINAL_ERROR_FAILURE_KINDS.get(terminal_token)
            if mapped_terminal is not None:
                return f"{exc_name}:{safe_code}:{terminal_token}", mapped_terminal
        return reason, "unknown"

    if safe_code is not None and safe_code in HOST_FAILURE_KINDS:
        return reason, safe_code

    direct_kind = getattr(exc, "failure_kind", None)
    if isinstance(direct_kind, str) and direct_kind in HOST_FAILURE_KINDS and direct_kind != "unknown":
        return reason, direct_kind

    is_timeout = (
        isinstance(exc, TimeoutError)
        or exc_name == "CodexChatTimeoutError"
        or getattr(exc, "native_routing_timeout", False) is True
    )
    if is_timeout:
        return reason, "executor_timeout"
    if safe_code is not None and safe_code in _CHAT_ERROR_CODE_FAILURE_KINDS:
        return reason, _CHAT_ERROR_CODE_FAILURE_KINDS[safe_code]
    if safe_code == "ark_ma_turn_failed":
        causal_kind = _causal_failure_kind(exc)
        if causal_kind is not None:
            return reason, causal_kind
    return reason, "unknown"

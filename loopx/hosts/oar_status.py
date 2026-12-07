"""Typed OAR error, endpoint, execution-engine, and public status helpers.

Keeps stateless telemetry projection, session-liveness/ended classification,
execution-engine validation, and shared protocol types separated from the
persistent socket/daemon transport in :mod:`loopx.hosts.oar_client`.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .oar_client import OarSessionClient

OAR_HOST_INFO_SCHEMA = "loopx_oar_session_host_info_v0"
OAR_TERMINAL_SESSION_REJECTIONS = frozenset({
    "runtime_exited",
    "session_released",
    "session_not_found",
    "oar_session_not_found",
    "oar_session_unavailable",
    "oar_session_archived",
    "transport_lost",
    "disposed",
    "exited",
})
OAR_ENDED_SESSION_STATUS_CODES = frozenset({
    "oar_session_not_found",
    "session_not_found",
    "session_released",
    "oar_session_archived",
    "runtime_exited",
    "disposed",
    "exited",
})
OAR_EXECUTION_ENGINE_ENV = "LOOPX_EXECUTION_ENGINE"
OAR_LEGACY_ENGINE_REMOVED_CODE = "oar_legacy_engine_removed"
OAR_PROMPT_SOCKET_GRACE_SECONDS = 15.0

StreamEventCallback = Callable[[dict[str, object]], None]


class OarHostError(RuntimeError):
    """Typed error returned by the LoopX OAR Session Host."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        failure_kind: str | None = None,
        recovery_kind: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.failure_kind = failure_kind
        self.recovery_kind = recovery_kind


@dataclass(frozen=True)
class OarHostEndpoint:
    host: str
    port: int
    auth_nonce: str
    pid: int
    fingerprint: str
    info_path: Path


def is_oar_root_event(event: Mapping[str, object], native_session_id: str | None) -> bool:
    """Match the root event lane used by OAR's promptAndWait result."""
    return (
        bool(native_session_id)
        and event.get("sessionId") == native_session_id
        and event.get("agentPath") == []
    )


def _bound_live_status(telemetry: dict[str, object], key: str) -> dict[str, object] | None:
    status = telemetry.get("status")
    if (telemetry.get("session_key") == key and isinstance(status, dict)
            and status.get("kind") in ("idle", "running") and status.get("released") is not True
            and telemetry.get("exited") is not True):
        return status
    return None


def oar_session_is_live(client: OarSessionClient, session_key: str) -> bool:
    """Check a bound Chat handle without starting another daemon."""
    try:
        telemetry = client.session_telemetry(session_key, status_only=True, timeout=5.0)
    except (OarHostError, OSError):
        return False
    return _bound_live_status(telemetry, session_key) is not None


def public_oar_status(telemetry: dict[str, object], key: str) -> dict[str, object]:
    """Return only user-facing status for the currently bound OAR stream."""
    status = _bound_live_status(telemetry, key)
    if status is None:
        raise ValueError("OAR session status unavailable")
    # Native status can include tool arguments, identifiers and failure text.
    # Publish only typed display values from the current session's projection.
    result: dict[str, object] = {"kind": status["kind"]}
    for field in ("model", "effort"):
        value = telemetry.get(field)
        if isinstance(value, str) and 0 < len(value) <= 160 and value.strip() and value.isprintable():
            result[field] = value
    phase = status.get("phase")
    if status["kind"] == "running":
        if phase in ("waiting_model", "thinking", "responding", "compacting"):
            result["phase"] = phase
        elif isinstance(phase, dict) and isinstance(phase.get("tool"), str):
            result["phase"] = "tool"
    outcome = status.get("lastTurnOutcome")
    if status["kind"] == "idle" and isinstance(outcome, dict) and outcome.get("kind") in ("completed", "aborted", "failed"):
        result["last_outcome"] = outcome["kind"]
    context = telemetry.get("context_usage")
    percent = context.get("percent") if isinstance(context, dict) else None
    if isinstance(percent, (int, float)) and not isinstance(percent, bool) and 0 <= percent <= 100:
        result["context_percent"] = percent
    persistence = telemetry.get("persistence")
    if isinstance(persistence, dict) and persistence.get("degraded") is True:
        result["persistence_degraded"] = True
        failed_count = persistence.get("failed_record_count")
        if type(failed_count) is int and failed_count > 0:
            result["failed_record_count"] = failed_count
    return result


def is_oar_session_ended_telemetry(telemetry: Mapping[str, object], key: str) -> bool:
    """Return True when telemetry positively reports a bound session as closed/released/exited."""
    if telemetry.get("session_key") != key:
        return False
    if telemetry.get("exited") is True:
        return True
    status = telemetry.get("status")
    if isinstance(status, str):
        return status in ("closed", "released", "exited")
    if isinstance(status, Mapping):
        return (
            status.get("released") is True
            or status.get("kind") in ("closed", "released", "exited")
        )
    return False


def public_oar_status_or_none(
    telemetry: dict[str, object], key: str,
) -> dict[str, object] | None:
    """Project live user-facing status, returning None when the bound session ended cleanly."""
    if is_oar_session_ended_telemetry(telemetry, key):
        return None
    return public_oar_status(telemetry, key)


def read_public_oar_status(
    client: OarSessionClient,
    session_key: str,
    *,
    timeout: float = 5.0,
) -> dict[str, object] | None:
    """Read live user-facing status for one bound OAR session, or None when released/exited."""
    try:
        telemetry = client.session_telemetry(session_key, status_only=True, timeout=timeout)
    except OarHostError as exc:
        if exc.code in OAR_ENDED_SESSION_STATUS_CODES:
            return None
        raise
    return public_oar_status_or_none(telemetry, session_key)


def legacy_execution_engine_env_error(
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Return a clear migration error if ``LOOPX_EXECUTION_ENGINE`` selects a retired/unsupported engine."""
    env = os.environ if environ is None else environ
    raw_value = env.get(OAR_EXECUTION_ENGINE_ENV)
    raw = raw_value.strip() if isinstance(raw_value, str) else ("" if raw_value is None else str(raw_value).strip())
    if not raw or raw.lower() == "oar":
        return None
    if raw.lower() == "legacy":
        return (
            f"{OAR_EXECUTION_ENGINE_ENV}=legacy has been removed; LoopX runs single-track on OAR. "
            f"Unset {OAR_EXECUTION_ENGINE_ENV} or set it to 'oar'."
        )
    return (
        f"Unsupported {OAR_EXECUTION_ENGINE_ENV}={raw!r}; LoopX runs single-track on OAR. "
        f"Unset {OAR_EXECUTION_ENGINE_ENV} or set it to 'oar'."
    )


def ensure_oar_execution_engine(environ: Mapping[str, str] | None = None) -> None:
    """Fail fast when a caller explicitly requests the retired legacy execution engine."""
    message = legacy_execution_engine_env_error(environ)
    if message is not None:
        raise OarHostError(
            OAR_LEGACY_ENGINE_REMOVED_CODE,
            message,
            failure_kind="contract_rejected",
        )


def oar_execution_engine_selected(environ: Mapping[str, str] | None = None) -> bool:
    """Validate ``LOOPX_EXECUTION_ENGINE`` and return True (OAR is the sole execution engine)."""
    ensure_oar_execution_engine(environ)
    return True

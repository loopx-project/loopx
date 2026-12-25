"""Compatibility shim; canonical owner lives in `loopx.managed_runtime.scheduler`."""

from __future__ import annotations

from ...managed_runtime.scheduler import (
    DEFAULT_MANAGED_POLL_INTERVAL_SECONDS as DEFAULT_MANAGED_POLL_INTERVAL_SECONDS,
    _process_managed_session as _process_managed_session,
    clear_steward_monitor_check_hints as clear_steward_monitor_check_hints,
    pump_managed_session_monitors as pump_managed_session_monitors,
    wake_managed_continuation as wake_managed_continuation,
)

__all__ = [
    "DEFAULT_MANAGED_POLL_INTERVAL_SECONDS",
    "_process_managed_session",
    "clear_steward_monitor_check_hints",
    "pump_managed_session_monitors",
    "wake_managed_continuation",
]

"""Compatibility shim; canonical owner lives in `loopx.managed_runtime.session_poll`."""

from __future__ import annotations

from ...managed_runtime.session_poll import (
    _draining_inbox as _draining_inbox,
    idle_for_poll as idle_for_poll,
    launch_resource as launch_resource,
    launching_resources as launching_resources,
    poll_continuation_only as poll_continuation_only,
    poll_retiring_inbox as poll_retiring_inbox,
    prioritize_deferred as prioritize_deferred,
    reconcile_draining_peer_inbox as reconcile_draining_peer_inbox,
    reconcile_inbox as reconcile_inbox,
)

__all__ = [
    "_draining_inbox",
    "idle_for_poll",
    "launch_resource",
    "launching_resources",
    "poll_continuation_only",
    "poll_retiring_inbox",
    "prioritize_deferred",
    "reconcile_draining_peer_inbox",
    "reconcile_inbox",
]

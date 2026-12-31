"""Canonical runtime package for Managed LoopX agent sessions.

Separates Managed LoopX session scheduling, polling, task lease guards,
worktree handoff, and session lifecycle entrypoints from Steward portfolio
bindings and Native Chat transport adapters.
"""

from __future__ import annotations

from ..capabilities.native_chat.managed_handoff import (
    delivered_context as delivered_context,
    prepare_core_executor_cutover as prepare_core_executor_cutover,
    previous_context as previous_context,
)
from ..capabilities.native_chat.managed_worktree import (
    initial_executor_worktree as initial_executor_worktree,
    missing_checkout as missing_checkout,
    observed_worktree as observed_worktree,
    rollback_unpublished_worktree as rollback_unpublished_worktree,
)
from ..capabilities.native_chat.steward_managed_mode import (
    MANAGED_SESSION_EXECUTOR_HOSTS as MANAGED_SESSION_EXECUTOR_HOSTS,
    ManagedContinuationPaused as ManagedContinuationPaused,
    ManagedSessionTurn as ManagedSessionTurn,
    prepare_managed_session_route as prepare_managed_session_route,
    require_managed_agent_session as require_managed_agent_session,
)
from .scheduler import (
    DEFAULT_MANAGED_POLL_INTERVAL_SECONDS as DEFAULT_MANAGED_POLL_INTERVAL_SECONDS,
    clear_steward_monitor_check_hints as clear_steward_monitor_check_hints,
    pump_managed_session_monitors as pump_managed_session_monitors,
    wake_managed_continuation as wake_managed_continuation,
)
from .session_poll import (
    idle_for_poll as idle_for_poll,
    launch_resource as launch_resource,
    launching_resources as launching_resources,
    poll_continuation_only as poll_continuation_only,
    poll_retiring_inbox as poll_retiring_inbox,
    prioritize_deferred as prioritize_deferred,
    reconcile_draining_peer_inbox as reconcile_draining_peer_inbox,
    reconcile_inbox as reconcile_inbox,
)
from .task_lease import (
    task_execution_lease as task_execution_lease,
    task_lease_proof as task_lease_proof,
)

__all__ = [
    "DEFAULT_MANAGED_POLL_INTERVAL_SECONDS",
    "MANAGED_SESSION_EXECUTOR_HOSTS",
    "ManagedContinuationPaused",
    "ManagedSessionTurn",
    "clear_steward_monitor_check_hints",
    "delivered_context",
    "idle_for_poll",
    "initial_executor_worktree",
    "launch_resource",
    "launching_resources",
    "missing_checkout",
    "observed_worktree",
    "poll_continuation_only",
    "poll_retiring_inbox",
    "prepare_core_executor_cutover",
    "prepare_managed_session_route",
    "previous_context",
    "prioritize_deferred",
    "pump_managed_session_monitors",
    "reconcile_draining_peer_inbox",
    "reconcile_inbox",
    "require_managed_agent_session",
    "rollback_unpublished_worktree",
    "task_execution_lease",
    "task_lease_proof",
    "wake_managed_continuation",
]

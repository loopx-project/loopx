"""Zero-dependency Todo CLI option constants shared by parser registration and runtime."""

from __future__ import annotations

from enum import Enum


class TodoContinuationPolicy(str, Enum):
    INDEPENDENT_HANDOFF = "independent_handoff"
    SAME_AGENT_NON_DELIVERY = "same_agent_non_delivery"


TODO_CONTINUATION_POLICY_VALUES = {
    policy.value for policy in TodoContinuationPolicy
}

DEFAULT_MAX_ACTIVE_DONE_TODOS_BEFORE_ARCHIVE = 12
DEFAULT_COMPLETED_TODO_ARCHIVE_HEADROOM = 2
ARCHIVE_COMPLETED_DEFAULT_MAX_ACTIVE_DONE = max(
    0,
    DEFAULT_MAX_ACTIVE_DONE_TODOS_BEFORE_ARCHIVE
    - DEFAULT_COMPLETED_TODO_ARCHIVE_HEADROOM,
)

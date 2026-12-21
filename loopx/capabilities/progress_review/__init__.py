"""Scoped progress-review sentinel capability.

Only the light policy surface is re-exported here so that configuration and
catalog modules can import it during interpreter start-up. Receipt I/O lives in
``loopx.capabilities.progress_review.receipt`` and is imported explicitly by its
consumers.
"""

from importlib import import_module
from typing import Any

__all__ = [
    "PROGRESS_REVIEW_POLICY_SCHEMA_VERSION",
    "progress_review_goal_policy",
    "progress_review_goal_policy_summary",
]

_EXPORTS: frozenset[str] = frozenset(__all__)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(".policy", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | _EXPORTS)

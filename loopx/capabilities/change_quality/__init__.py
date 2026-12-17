from importlib import import_module
from typing import Any

from .policy import (
    CHANGE_QUALITY_POLICY_SCHEMA_VERSION,
    change_quality_goal_policy,
    change_quality_goal_policy_summary,
)

__all__ = [
    "CHANGE_QUALITY_POLICY_SCHEMA_VERSION",
    "build_change_quality_prepare_packet",
    "change_quality_goal_policy",
    "change_quality_goal_policy_summary",
    "record_change_quality_receipt",
    "verify_change_quality_receipt",
]


def __getattr__(name: str) -> Any:
    # Machine defaults and policy reads do not inspect a repository.
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(".receipt", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))

"""Decode current and retained check readbacks; decision rules belong to TS."""
from collections.abc import Mapping
from typing import Any


def configured_checks(value: Any) -> dict[str, Any] | None:
    # The old wire flag is decoded here only. New readback carries the actual
    # criteria or no command configuration; default outcome review is separate.
    if isinstance(value, Mapping) and value.get("enabled") is not False and isinstance(value.get("criteria"), list):
        return dict(value)
    return None


def has_acceptance_readback(value: Mapping[str, Any]) -> bool:
    """Decode the independent parts of a current or retained public projection."""
    return configured_checks(value) is not None or any(
        value.get(key) for key in ("outcome_requirements", "goal_objective", "acceptance_tree")
    )


def attached_acceptance_contract(item: dict[str, Any], asset: dict[str, Any]) -> dict[str, Any] | None:
    for source in (item, asset, item.get("agent_todos"), asset.get("agent_todos")):
        candidate = source.get("goal_acceptance_contract") if isinstance(source, dict) else None
        if isinstance(candidate, dict) and has_acceptance_readback(candidate):
            return candidate
    return None

from __future__ import annotations

import argparse
import importlib
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..control_plane.goals.operator_actions import (
        GOAL_ACTION_CATALOG_SCHEMA_VERSION,
        build_goal_action_catalog,
        render_goal_action_catalog_markdown,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "GOAL_ACTION_CATALOG_SCHEMA_VERSION": (
        "..control_plane.goals.operator_actions",
        "GOAL_ACTION_CATALOG_SCHEMA_VERSION",
    ),
    "build_goal_action_catalog": (
        "..control_plane.goals.operator_actions",
        "build_goal_action_catalog",
    ),
    "render_goal_action_catalog_markdown": (
        "..control_plane.goals.operator_actions",
        "render_goal_action_catalog_markdown",
    ),
}


def _ensure_runtime_imports() -> None:
    module_cache: dict[str, Any] = {}
    module_globals = globals()
    for name, (module_name, attr_name) in _LAZY_EXPORTS.items():
        if name in module_globals:
            continue
        module = module_cache.get(module_name)
        if module is None:
            module = importlib.import_module(module_name, __package__)
            module_cache[module_name] = module
        module_globals[name] = getattr(module, attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_EXPORTS:
        module_name, attr_name = _LAZY_EXPORTS[name]
        value = getattr(importlib.import_module(module_name, __package__), attr_name)
        globals().setdefault(name, value)
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]


def register_goal_actions_command(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    parser = subparsers.add_parser(
        "goal-actions",
        help="List fresh typed owner actions for one Goal.",
    )
    parser.add_argument(
        "--goal-id", required=True, help="Goal id present in the active registry."
    )


def handle_goal_actions_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    print_payload: PrintPayload,
) -> int:
    _ensure_runtime_imports()
    try:
        payload = build_goal_action_catalog(
            registry_path=registry_path,
            goal_id=args.goal_id,
            runtime_root_override=args.runtime_root,
        )
    except Exception as exc:
        payload = {
            "ok": False,
            "schema_version": GOAL_ACTION_CATALOG_SCHEMA_VERSION,
            "goal_id": args.goal_id,
            "actions": [],
            "error": str(exc),
        }
    print_payload(payload, args.format, render_goal_action_catalog_markdown)
    return 0 if payload.get("ok") else 1

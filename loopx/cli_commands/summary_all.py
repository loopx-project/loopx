from __future__ import annotations

import argparse
import importlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..control_plane.presentation.global_manager_contract import (
        GLOBAL_MANAGER_COMMAND_RESPONSE_SCHEMA_VERSION,
    )
    from ..goal_portfolio import build_goal_portfolio, render_goal_portfolio
    from ..global_risks import (
        build_global_risks,
        build_global_risks_error,
        render_global_risks_markdown,
    )
    from ..global_todos import (
        build_global_todos,
        build_global_todos_error,
        render_global_todos_markdown,
    )
    from ..summary_all import (
        build_global_gates,
        build_global_gates_error,
        build_summary_all,
        render_global_gates_markdown,
        render_summary_all_markdown,
    )
    from .global_lifecycle import (
        build_global_lifecycle,
        build_global_lifecycle_error,
        render_global_lifecycle_markdown,
    )

from .summary_all_registration import (
    GLOBAL_LIFECYCLE_SUBCOMMAND,
    register_summary_all_command as register_summary_all_command,
)

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "GLOBAL_MANAGER_COMMAND_RESPONSE_SCHEMA_VERSION": (
        "..control_plane.presentation.global_manager_contract",
        "GLOBAL_MANAGER_COMMAND_RESPONSE_SCHEMA_VERSION",
    ),
    "build_goal_portfolio": ("..goal_portfolio", "build_goal_portfolio"),
    "render_goal_portfolio": ("..goal_portfolio", "render_goal_portfolio"),
    "build_global_risks": ("..global_risks", "build_global_risks"),
    "build_global_risks_error": ("..global_risks", "build_global_risks_error"),
    "render_global_risks_markdown": ("..global_risks", "render_global_risks_markdown"),
    "build_global_todos": ("..global_todos", "build_global_todos"),
    "build_global_todos_error": ("..global_todos", "build_global_todos_error"),
    "render_global_todos_markdown": ("..global_todos", "render_global_todos_markdown"),
    "build_global_gates": ("..summary_all", "build_global_gates"),
    "build_global_gates_error": ("..summary_all", "build_global_gates_error"),
    "build_summary_all": ("..summary_all", "build_summary_all"),
    "render_global_gates_markdown": ("..summary_all", "render_global_gates_markdown"),
    "render_summary_all_markdown": ("..summary_all", "render_summary_all_markdown"),
    "build_global_lifecycle": (".global_lifecycle", "build_global_lifecycle"),
    "build_global_lifecycle_error": (".global_lifecycle", "build_global_lifecycle_error"),
    "render_global_lifecycle_markdown": (
        ".global_lifecycle",
        "render_global_lifecycle_markdown",
    ),
}


def _ensure_lazy_exports(*names: str) -> None:
    module_cache: dict[str, Any] = {}
    module_globals = globals()
    for name in names:
        if name in module_globals:
            continue
        module_name, attr_name = _LAZY_EXPORTS[name]
        module = module_cache.get(module_name)
        if module is None:
            module = importlib.import_module(module_name, __package__)
            module_cache[module_name] = module
        module_globals[name] = getattr(module, attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_EXPORTS:
        _ensure_lazy_exports(name)
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]


def handle_summary_all_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    if args.command not in {
        "goal-portfolio",
        "global-summary",
        "global-gates",
        "global-todos",
        "global-risks",
        GLOBAL_LIFECYCLE_SUBCOMMAND,
    }:
        return None
    if args.command == "goal-portfolio":
        if getattr(args, "context_todo_id", None) is not None and not args.manager_view:
            payload = {"ok": False, "error": "--todo-id requires --manager-view todos and one --goal-id.", "rows": []}
            print_payload(payload, output_format(args), lambda p: json.dumps(p, ensure_ascii=False, indent=2))
            return 1
        if args.manager_view:
            from ..capabilities.manager_context.evidence_export import export_page
            try:
                payload = export_page(registry_path, runtime_root_arg, args)
            except (OSError, ValueError, TypeError):
                payload = {"ok": False, "error": "manager_evidence_unavailable_or_invalid", "rows": []}
            print_payload(payload, output_format(args), lambda p: json.dumps(p, ensure_ascii=False, indent=2))
            return 0 if payload.get("ok") else 1
        try:
            _ensure_lazy_exports("build_goal_portfolio", "render_goal_portfolio")
            payload = build_goal_portfolio(
                registry_path=registry_path,
                runtime_root_override=runtime_root_arg,
                goal_ids=args.portfolio_goal_ids,
                limit=args.limit,
                max_age_hours=args.max_age_hours,
            )
        except ValueError:
            payload = {
                "ok": False, "error": "Invalid portfolio scope or bounds.",
                "coverage": {"discovered": None, "verified": 0, "complete": False},
                "goals": [],
            }
        print_payload(payload, output_format(args), render_goal_portfolio)
        return 0 if payload.get("ok") else 1
    if args.command == GLOBAL_LIFECYCLE_SUBCOMMAND:
        _ensure_lazy_exports(
            "build_global_lifecycle",
            "build_global_lifecycle_error",
            "render_global_lifecycle_markdown",
        )
        phases = list(getattr(args, "lifecycle_phases", None) or [])
        try:
            payload = build_global_lifecycle(
                registry_path=registry_path,
                runtime_root_override=runtime_root_arg,
                limit=max(1, args.limit),
                phases=phases,
                agent_id=args.agent_id,
            )
        except Exception as exc:
            payload = build_global_lifecycle_error(
                exc, limit=max(1, args.limit), phases=phases
            )
        print_payload(payload, output_format(args), render_global_lifecycle_markdown)
        return 0 if payload.get("ok") else 1
    if args.command == "global-risks":
        _ensure_lazy_exports(
            "build_global_risks",
            "build_global_risks_error",
            "render_global_risks_markdown",
        )
        try:
            payload = build_global_risks(
                registry_path=registry_path,
                runtime_root_override=runtime_root_arg,
                agent_id=args.agent_id,
                time_range=args.time_range,
                limit=max(1, args.limit),
            )
        except Exception as exc:
            payload = build_global_risks_error(exc, time_range=args.time_range)
        print_payload(payload, output_format(args), render_global_risks_markdown)
        return 0 if payload.get("ok") else 1
    if args.command == "global-gates":
        _ensure_lazy_exports(
            "build_global_gates",
            "build_global_gates_error",
            "render_global_gates_markdown",
        )
        try:
            payload = build_global_gates(
                registry_path=registry_path,
                runtime_root_override=runtime_root_arg,
                agent_id=args.agent_id,
                limit=max(1, args.limit),
            )
        except Exception as exc:
            payload = build_global_gates_error(exc)
        print_payload(payload, output_format(args), render_global_gates_markdown)
        return 0 if payload.get("ok") else 1
    if args.command == "global-todos":
        _ensure_lazy_exports(
            "build_global_todos",
            "build_global_todos_error",
            "render_global_todos_markdown",
        )
        try:
            payload = build_global_todos(
                registry_path=registry_path,
                runtime_root_override=runtime_root_arg,
                agent_id=args.agent_id,
                limit=max(1, args.limit),
            )
        except Exception as exc:
            payload = build_global_todos_error(exc)
        print_payload(payload, output_format(args), render_global_todos_markdown)
        return 0 if payload.get("ok") else 1

    _ensure_lazy_exports(
        "GLOBAL_MANAGER_COMMAND_RESPONSE_SCHEMA_VERSION",
        "build_summary_all",
        "render_summary_all_markdown",
    )
    try:
        payload = build_summary_all(
            registry_path=registry_path,
            runtime_root_override=runtime_root_arg,
            agent_id=args.agent_id,
            time_range=args.time_range,
            limit=max(1, args.limit),
        )
    except Exception as exc:
        payload = {
            "ok": False,
            "schema_version": GLOBAL_MANAGER_COMMAND_RESPONSE_SCHEMA_VERSION,
            "request": {
                "schema_version": "global_manager_command_request_v0",
                "command": "/loopx-global-summary",
                "legacy_aliases": ["/loop-global-summary"],
                "privacy_mode": "public_safe_summary",
                "dry_run": True,
            },
            "error": str(exc),
        }
    print_payload(payload, output_format(args), render_summary_all_markdown)
    return 0 if payload.get("ok") else 1

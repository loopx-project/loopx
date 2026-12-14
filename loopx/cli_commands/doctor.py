from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any
from pathlib import Path

from ..control_plane.runtime.byoc_zero_egress import inspect_byoc_zero_egress
from ..doctor import collect_doctor, render_doctor_markdown
from ..host_loop_activation import SUPPORTED_AGENT_TYPES


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
AddFormat = Callable[[argparse.ArgumentParser], None]


def register_doctor_command(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: AddFormat,
) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "doctor",
        help="Diagnose local CLI installation, PATH, wrapper, and import health.",
    )
    add_subcommand_format(parser)
    parser.add_argument(
        "--deep",
        action="store_true",
        help="Run slower representative release-candidate checks.",
    )
    parser.add_argument(
        "--restart-runtime",
        action="store_true",
        help=(
            "Stop the managed Effect runtime serving this revision so the next "
            "request resolves Node from PATH again. Use after installing a "
            "qualified Node when a reused runtime reports SQLite not qualified."
        ),
    )
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--installation-only",
        action="store_true",
        help="Check the installed package and toolchain without inspecting user projects or integrations.",
    )
    scope.add_argument(
        "--agent-type",
        choices=SUPPORTED_AGENT_TYPES,
        help=(
            "Evaluate host-specific integration checks. For other-agent, custom-host "
            "skill delivery replaces the Codex skill-directory check."
        ),
    )
    for option, help_text in (
        ("--zcode-cli", "ZCode CLI executable or existing JS bundle; requires --agent-type zcode."),
        ("--zcode-desktop", "ZCode Desktop executable, installation directory or .app bundle; requires --agent-type zcode."),
        ("--zcode-source", "ZCode source checkout; its package and built CLI versions are reported separately. Requires --agent-type zcode."),
    ):
        parser.add_argument(option, metavar="PATH", help=help_text)
    return parser


def _resolve_doctor_route_inputs(
    *,
    registry_path: Path | None,
    runtime_root_override: str | None,
    registry_was_configured: bool | None,
    installation_only: bool,
) -> tuple[Path | None, str | None]:
    if registry_path is None or registry_was_configured is not False:
        return registry_path, runtime_root_override
    if installation_only or runtime_root_override is not None:
        return None, runtime_root_override
    from ..paths import RuntimeRouteStatus, configured_runtime_route

    route = configured_runtime_route(registry_path=registry_path)
    if route.get("default_status") is None:
        return None, None
    if route.get("status") == RuntimeRouteStatus.CONFIGURED:
        return None, str(route["selected_runtime_root"])
    return registry_path, None


def handle_doctor_command(
    args: argparse.Namespace,
    print_payload: PrintPayload,
    *,
    registry_path: Path | None = None,
    registry_was_configured: bool | None = None,
) -> int:
    host_options = {
        name: getattr(args, name, None)
        for name in ("zcode_cli", "zcode_desktop", "zcode_source")
        if getattr(args, name, None) is not None
    }
    if host_options and args.agent_type != "zcode":
        raise ValueError("ZCode path options require doctor --agent-type zcode.")
    output_format = getattr(args, "subcommand_format", None) or args.format
    byoc = inspect_byoc_zero_egress()
    if byoc is not None and not byoc["ready"]:
        print_payload({"ok": False, "byoc_zero_egress": byoc}, output_format, _render_byoc_doctor)
        return 1
    restart: dict[str, Any] | None = None
    if bool(getattr(args, "restart_runtime", False)):
        from ..control_plane.effect_runtime import restart_effect_runtime

        restart = restart_effect_runtime()
    installation_only = bool(getattr(args, "installation_only", False))
    effective_registry_path, effective_runtime_root = _resolve_doctor_route_inputs(
        registry_path=registry_path,
        runtime_root_override=getattr(args, "runtime_root", None),
        registry_was_configured=registry_was_configured,
        installation_only=installation_only,
    )
    payload = collect_doctor(
        deep=bool(args.deep),
        agent_type=args.agent_type,
        installation_only=installation_only,
        registry_path=effective_registry_path,
        runtime_root_override=effective_runtime_root,
        **host_options,
    )
    if restart is not None:
        payload["effect_runtime_restart"] = restart
    if byoc is not None:
        payload["byoc_zero_egress"] = byoc
    print_payload(payload, output_format, _render_byoc_doctor if byoc is not None else render_doctor_markdown)
    return 0 if payload.get("ok") else 1


def _render_byoc_doctor(payload: dict[str, Any]) -> str:
    status = payload["byoc_zero_egress"]
    if not status["ready"]:
        return (
            f"LoopX BYOC zero egress: unavailable ({status['reason']}).\n"
            "Use LOOPX_BYOC_ZERO_EGRESS=1 in a Linux loopback-only namespace with all "
            "capabilities dropped, no new privileges, and no inherited sockets. Usage statistics are suppressed."
        )
    return render_doctor_markdown(payload) + "\n\nBYOC zero egress: loopback only. Usage statistics are suppressed."

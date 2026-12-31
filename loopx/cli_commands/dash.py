"""`loopx dash` — offline static session dash snapshot (live server deprecated).

``loopx dash generate`` renders a one-shot static HTML or JSON snapshot from
Core status projections. Live ``loopx dash`` / ``loopx dash serve`` polling is
deprecated in favor of ``loopx workbench start --with-core`` (pass ``--legacy``
for temporary fallback).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
import shlex
from typing import Any
from urllib.parse import quote

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "cli_option_args": ("..command_invocation", "cli_option_args"),
    "explicit_global_cli_argv": ("..command_invocation", "explicit_global_cli_argv"),
    "LocalCoordinationAuthorityUnavailable": (
        "..control_plane.coordination.local_authority",
        "LocalCoordinationAuthorityUnavailable",
    ),
    "DEFAULT_DASH_HOST": ("..dash_server", "DEFAULT_DASH_HOST"),
    "DEFAULT_DASH_PORT": ("..dash_server", "DEFAULT_DASH_PORT"),
    "DEFAULT_DASH_REFRESH_SECONDS": ("..dash_server", "DEFAULT_DASH_REFRESH_SECONDS"),
    "normalize_dash_goal_id": ("..dash_server", "normalize_dash_goal_id"),
    "serve_dash": ("..dash_server", "serve_dash"),
    "build_session_dash_projection": (
        "..presentation.projections.session_dash",
        "build_session_dash_projection",
    ),
    "render_session_dash_html": (
        "..presentation.renderers.session_dash_html",
        "render_session_dash_html",
    ),
    "scan_public_boundary_text": (
        "..presentation.public_safety",
        "scan_public_boundary_text",
    ),
    "collect_status": ("..status", "collect_status"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    module_name, attr_name = _LAZY_IMPORTS[name]
    return getattr(import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_IMPORTS:
        return _resolve(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


PrintPayload = Callable[[dict[str, object], str, Callable[[dict[str, object]], str]], None]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]

DASH_COMMAND = "dash"


def _render_markdown(payload: dict[str, object]) -> str:
    lines = ["# LoopX Session Dash", ""]
    for key in (
        "ok",
        "mode",
        "deprecated",
        "started",
        "focus_goal_id",
        "focus_goal_hash",
        "recommended_command",
        "static_export_command",
        "legacy_fallback_command",
        "url",
        "refresh_seconds",
        "html_path",
        "html_bytes",
        "boundary_ok",
        "write_performed",
        "error_code",
        "error",
    ):
        if key in payload:
            lines.append(f"- **{key}**: `{payload[key]}`")
    projection = payload.get("projection")
    if isinstance(projection, dict):
        overview = projection.get("overview") or {}
        lines.extend(
            [
                f"- **schema_version**: `{projection.get('schema_version')}`",
                f"- **mode**: `{projection.get('mode')}`",
                f"- **sessions**: `{overview.get('session_count', 0)}`",
                f"- **goals**: `{overview.get('goal_count', 0)}`",
                f"- **goals_by_status**: `{overview.get('goals_by_status')}`",
                f"- **open_agent_todos**: `{overview.get('open_agent_todos', 0)}`",
                f"- **open_user_todos**: `{overview.get('open_user_todos', 0)}`",
                f"- **done_todos**: `{overview.get('done_todos', 0)}`",
                f"- **runs_24h**: `{overview.get('runs_24h', 0)}`",
            ]
        )
    return "\n".join(lines) + "\n"


def register_dash_commands(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: AddFormat,
) -> None:
    parser = subparsers.add_parser(
        DASH_COMMAND,
        help=(
            "Generate a static session dash snapshot (`loopx dash generate`); "
            "live `loopx dash [serve]` polling is deprecated for `loopx workbench start --with-core`."
        ),
    )
    add_subcommand_format(parser)
    parser.add_argument(
        "--goal-id",
        default=None,
        help="Narrow the panel or snapshot to one goal. Defaults to the whole fleet.",
    )
    parser.add_argument(
        "--host", default=_resolve("DEFAULT_DASH_HOST"), help="Loopback bind host."
    )
    parser.add_argument("--port", type=int, default=_resolve("DEFAULT_DASH_PORT"))
    parser.add_argument(
        "--refresh-seconds",
        type=int,
        default=_resolve("DEFAULT_DASH_REFRESH_SECONDS"),
    )
    parser.add_argument("--verbose", action="store_true", help="Print HTTP request logs.")
    parser.add_argument(
        "--legacy",
        action="store_true",
        help="Explicitly start the deprecated live loopback session dash server.",
    )
    sub = parser.add_subparsers(dest="dash_command")

    serve_help = (
        "Deprecated live panel. Use `loopx workbench start --with-core` in the full LoopX "
        "installation or `loopx dash generate` for a snapshot. Pass --legacy for fallback."
    )
    serve = sub.add_parser("serve", help=serve_help, description=serve_help)
    # Inherit options parsed by `dash`; only explicit child options override them.
    serve.add_argument(
        "--format",
        dest="subcommand_format",
        choices=["markdown", "json"],
        default=argparse.SUPPRESS,
        help="Output format for this subcommand. Equivalent to global --format before the command.",
    )
    serve.add_argument(
        "--goal-id",
        default=argparse.SUPPRESS,
        help="Narrow the panel to one goal. Defaults to the whole fleet.",
    )
    serve.add_argument("--host", default=argparse.SUPPRESS, help="Loopback bind host.")
    serve.add_argument("--port", type=int, default=argparse.SUPPRESS)
    serve.add_argument("--refresh-seconds", type=int, default=argparse.SUPPRESS)
    serve.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS, help="Print HTTP request logs.")
    serve.add_argument(
        "--legacy",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Explicitly start the deprecated live loopback session dash server.",
    )

    generate = sub.add_parser(
        "generate",
        help="Render one self-contained HTML snapshot from public-safe projections.",
    )
    generate.add_argument(
        "--format",
        dest="subcommand_format",
        choices=["markdown", "json"],
        default=argparse.SUPPRESS,
        help="Output format for this subcommand. Equivalent to global --format before the command.",
    )
    generate.add_argument(
        "--goal-id",
        default=argparse.SUPPRESS,
        help="Narrow the snapshot to one goal. Defaults to the whole fleet.",
    )
    generate.add_argument("--out", default=None, help="Output HTML path. Prints to stdout when omitted.")
    generate.add_argument(
        "--no-boundary-scan",
        action="store_true",
        help="Skip the public/private boundary scan before reporting success.",
    )


def handle_dash_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    print_payload: PrintPayload,
    output_format: FormatSelector,
    registry_was_supplied: bool = False,
) -> int | None:
    if args.command != DASH_COMMAND:
        return None
    command = str(args.dash_command or "serve")
    if command == "serve":
        return _handle_serve(
            args,
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
            registry_was_supplied=registry_was_supplied,
            print_payload=print_payload,
            output_format=output_format,
        )
    if command == "generate":
        return _handle_generate(args, registry_path=registry_path, runtime_root_arg=runtime_root_arg, print_payload=print_payload, output_format=output_format)
    print_payload(
        {"ok": False, "error": f"unknown dash command: {command}"},
        output_format(args),
        _render_markdown,
    )
    return 1


def _handle_serve(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    print_payload: PrintPayload,
    output_format: FormatSelector,
    registry_was_supplied: bool = False,
) -> int:
    try:
        focus_goal_id = _resolve("normalize_dash_goal_id")(args.goal_id)
    except ValueError as exc:
        print_payload(
            {
                "ok": False,
                "mode": "serve",
                "registry": str(registry_path),
                "error_code": "invalid_goal_id",
                "error": str(exc),
            },
            output_format(args),
            _render_markdown,
        )
        return 1
    if not bool(getattr(args, "legacy", False)):
        from .workbench import workbench_cli_is_available

        workbench_cli_available = workbench_cli_is_available()
        cli_option_args = _resolve("cli_option_args")
        default_dash_host = _resolve("DEFAULT_DASH_HOST")
        default_dash_port = _resolve("DEFAULT_DASH_PORT")
        default_dash_refresh_seconds = _resolve("DEFAULT_DASH_REFRESH_SECONDS")
        global_prefix = _resolve("explicit_global_cli_argv")(
            args,
            registry_path=registry_path,
            registry_was_supplied=registry_was_supplied,
            runtime_root_override=runtime_root_arg,
        )
        export_parts = [*global_prefix, "dash", "generate"]
        legacy_parts = [*global_prefix, "dash", "serve", "--legacy"]
        if focus_goal_id:
            export_parts.extend(cli_option_args("--goal-id", focus_goal_id))
            legacy_parts.extend(cli_option_args("--goal-id", focus_goal_id))
        if getattr(args, "host", default_dash_host) != default_dash_host:
            legacy_parts.extend(cli_option_args("--host", args.host))
        if getattr(args, "port", default_dash_port) != default_dash_port:
            legacy_parts.extend(["--port", str(args.port)])
        if (
            getattr(args, "refresh_seconds", default_dash_refresh_seconds)
            != default_dash_refresh_seconds
        ):
            legacy_parts.extend(["--refresh-seconds", str(args.refresh_seconds)])
        if bool(getattr(args, "verbose", False)):
            legacy_parts.append("--verbose")
        static_export_command = shlex.join(export_parts)
        legacy_fallback_command = shlex.join(legacy_parts)
        recommended_command = (
            shlex.join([*global_prefix, "workbench", "start", "--with-core"])
            if workbench_cli_available
            else static_export_command
        )
        focus_goal_hash = (
            f"#/goals/{quote(focus_goal_id, safe='')}/overview"
            if focus_goal_id
            else None
        )
        payload: dict[str, object] = {
            "ok": False,
            "mode": "serve",
            "deprecated": True,
            "started": False,
            "workbench_cli_available": workbench_cli_available,
            "focus_goal_id": focus_goal_id,
            "registry": str(registry_path),
            "error_code": "dash_serve_deprecated",
            "recommended_command": recommended_command,
            "static_export_command": static_export_command,
            "legacy_fallback_command": legacy_fallback_command,
        }
        if focus_goal_hash is not None:
            payload["focus_goal_hash"] = focus_goal_hash
        if workbench_cli_available:
            payload["error"] = (
                "`loopx dash` live polling panel is deprecated and does not start by default. "
                f"Use `{recommended_command}` for live fleet and single-Goal progress"
                + (f" (`{focus_goal_hash}`)" if focus_goal_hash else "")
                + f", `{static_export_command}` for a one-shot offline snapshot, "
                f"or `{legacy_fallback_command}` as an explicit temporary fallback."
            )
        else:
            payload["error"] = (
                "`loopx dash` live polling panel is deprecated and standalone loopx-core does not bundle "
                f"`loopx workbench`. Use `{static_export_command}` for a one-shot offline snapshot, "
                f"or `{legacy_fallback_command}` as an explicit temporary fallback."
            )
        print_payload(
            payload,
            output_format(args),
            _render_markdown,
        )
        return 1
    try:
        _resolve("serve_dash")(
            registry_path=registry_path,
            runtime_root_override=runtime_root_arg,
            host=args.host,
            port=args.port,
            goal_id=focus_goal_id,
            refresh_seconds=args.refresh_seconds,
            verbose=bool(args.verbose),
        )
    except Exception as exc:
        print_payload(
            {
                "ok": False,
                "registry": str(registry_path),
                "error": str(exc),
            },
            output_format(args),
            _render_markdown,
        )
        return 1
    return 0


def _handle_generate(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    print_payload: PrintPayload,
    output_format: FormatSelector,
) -> int:
    try:
        focus_goal_id = _resolve("normalize_dash_goal_id")(args.goal_id)
    except ValueError as exc:
        print_payload(
            {
                "ok": False,
                "mode": "generate",
                "focus_goal_id": None,
                "error_code": "invalid_goal_id",
                "error": str(exc),
                "write_performed": False,
            },
            output_format(args),
            _render_markdown,
        )
        return 1
    local_authority_unavailable = _resolve("LocalCoordinationAuthorityUnavailable")
    try:
        status_payload = _resolve("collect_status")(
            registry_path=registry_path,
            runtime_root_override=runtime_root_arg,
            limit=20,
            goal_id=focus_goal_id,
        )
    except local_authority_unavailable as exc:
        print_payload(
            {
                "ok": False,
                "mode": "generate",
                "focus_goal_id": focus_goal_id,
                "error_code": exc.code,
                "error": str(exc),
                "write_performed": False,
            },
            output_format(args),
            _render_markdown,
        )
        return 1
    projection = _resolve("build_session_dash_projection")(
        status_payload=status_payload,
        run_history=_as_mapping(status_payload.get("run_history")),
        todo_index=_as_mapping(status_payload.get("todo_index")),
        agent_management=_as_mapping(status_payload.get("agent_management_projection")),
        usage_summary=_as_mapping(status_payload.get("usage_summary")),
        focus_goal_id=focus_goal_id,
        generated_at=_as_mapping(status_payload.get("usage_summary") or {}).get(
            "generated_at"
        ),
    )
    if not projection.get("sessions") and not projection.get("unassigned_goals"):
        error_payload: dict[str, object]
        if focus_goal_id:
            error = (
                f"goal '{focus_goal_id}' is unavailable in status projection"
                if status_payload.get("ok") is False
                else f"goal '{focus_goal_id}' not found in status projection"
            )
            error_payload = {
                "ok": False,
                "focus_goal_id": focus_goal_id,
                "error": error,
            }
        else:
            error_payload = {
                "ok": False,
                "error": "no active goals found; pass --goal-id",
            }
        print_payload(
            error_payload,
            output_format(args),
            _render_markdown,
        )
        return 1
    html = _resolve("render_session_dash_html")(projection)

    boundary_ok = True
    boundary_warnings: list[str] = []
    if not args.no_boundary_scan:
        boundary = _resolve("scan_public_boundary_text")(html)
        boundary_ok = boundary.get("ok", False)
        boundary_warnings = [str(w) for w in boundary.get("warnings", [])]

    if not boundary_ok:
        # Gate before any output is produced: the scan runs before payload
        # assembly or file creation, so a private marker can never reach the
        # --out file or leak through the html/html_path/projection fields.
        print_payload(
            {
                "ok": False,
                "mode": "generate",
                "focus_goal_id": projection.get("focus_goal_id"),
                "generated_at": projection.get("generated_at"),
                "boundary_ok": False,
                "boundary_warnings": boundary_warnings,
                "write_performed": False,
                "error": "public/private boundary scan failed; output withheld",
            },
            output_format(args),
            _render_markdown,
        )
        return 1

    payload: dict[str, object] = {
        "ok": True,
        "mode": "generate",
        "focus_goal_id": projection.get("focus_goal_id"),
        "generated_at": projection.get("generated_at"),
        "projection": projection,
        "html_bytes": len(html.encode("utf-8")),
        "boundary_ok": True,
        "boundary_warnings": boundary_warnings,
    }

    if args.out:
        out_path = Path(args.out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html, encoding="utf-8")
        payload["html_path"] = str(out_path)
        payload["write_performed"] = True
    else:
        payload["html"] = html
        payload["write_performed"] = False

    print_payload(payload, output_format(args), _render_markdown)
    return 0


def _as_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}

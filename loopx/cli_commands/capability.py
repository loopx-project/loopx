from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path

from ..capabilities.catalog import (
    build_capability_catalog_packet,
    build_capability_detail_packet,
    render_capability_catalog_markdown,
    render_capability_detail_markdown,
)
from ..extensions.capability_admission import (
    bind_external_capability_to_goal,
    invoke_external_capability,
)
from ..extensions.runtime import (
    MAX_EXTENSION_REQUEST_BYTES,
    default_extension_state_file,
)
from ..history import load_registry
from ..paths import resolve_runtime_root

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]


def _add_extension_manifest_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--extension-manifest",
        action="append",
        default=[],
        help=(
            "Declare one extension manifest for this catalog read without "
            "installing or enabling it. Repeat for multiple manifests."
        ),
    )
    parser.set_defaults(capability_operation_parser=parser)


def _expand_path(value: str | Path, label: str) -> Path:
    try:
        return Path(value).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{label} could not expand home directory: {exc}") from exc


def _load_json_object(path_text: str, *, label: str) -> dict[str, object]:
    if not str(path_text).strip():
        raise ValueError(f"{label} path must be non-empty")
    try:
        if path_text == "-":
            binary_stdin = getattr(sys.stdin, "buffer", None)
            if binary_stdin is not None:
                raw = binary_stdin.read(MAX_EXTENSION_REQUEST_BYTES + 1)
            else:
                raw = sys.stdin.read(MAX_EXTENSION_REQUEST_BYTES + 1).encode("utf-8")
        else:
            with _expand_path(path_text, label).open("rb") as input_file:
                raw = input_file.read(MAX_EXTENSION_REQUEST_BYTES + 1)
        if len(raw) > MAX_EXTENSION_REQUEST_BYTES:
            raise ValueError(f"{label} exceeds the 1000000-byte limit")
        payload = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} must be a readable JSON object") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must be a JSON object")
    return payload


def _render_external_invocation(payload: dict[str, object]) -> str:
    lines = ["# LoopX External Capability Invocation", ""]
    for key in (
        "status",
        "capability_id",
        "operation",
        "effect_class",
        "invocation_id",
        "dry_run",
        "executed",
        "request_digest",
        "provider_result_digest",
        "error",
    ):
        if key in payload:
            lines.append(f"- {key}: `{payload.get(key)}`")
    return "\n".join(lines) + "\n"


def _render_external_binding(payload: dict[str, object]) -> str:
    lines = ["# LoopX Goal External Capability Binding", ""]
    for key in (
        "status",
        "goal_id",
        "capability_id",
        "binding_digest",
        "dry_run",
        "executed",
        "changed",
        "written",
        "turn_required",
        "quota_spent",
        "error",
    ):
        if key in payload:
            lines.append(f"- {key}: `{payload.get(key)}`")
    return "\n".join(lines) + "\n"


def register_capability_commands(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: AddFormat,
) -> None:
    capability_parser = subparsers.add_parser(
        "capability",
        help="Inspect real LoopX product capability paths.",
    )
    capability_sub = capability_parser.add_subparsers(
        dest="capability_command",
        required=True,
    )
    list_parser = capability_sub.add_parser(
        "list",
        help="List implemented product capability paths.",
    )
    add_subcommand_format(list_parser)
    _add_extension_manifest_argument(list_parser)
    show_parser = capability_sub.add_parser(
        "show",
        help="Show CLI, protocol, smoke, and boundary details for a capability.",
    )
    add_subcommand_format(show_parser)
    show_parser.add_argument(
        "capability_id",
        help="Capability id to inspect.",
    )
    _add_extension_manifest_argument(show_parser)
    inspect_parser = capability_sub.add_parser(
        "inspect",
        help="Read this Goal's effective settings and optional coordinator guidance.",
    )
    add_subcommand_format(inspect_parser)
    inspect_parser.add_argument("--goal-id", required=True)
    inspect_parser.add_argument(
        "--agent-id", help="Registered coordinator; requires --phase."
    )
    inspect_parser.add_argument(
        "--phase",
        choices=("before_plan", "before_delegate", "after_delegate_result"),
        help="Read the existing bounded context projection; requires --agent-id.",
    )
    inspect_parser.set_defaults(capability_operation_parser=inspect_parser)
    bind_parser = capability_sub.add_parser(
        "bind",
        help="Preview or persist one exact external capability binding for a Goal.",
    )
    add_subcommand_format(bind_parser)
    bind_parser.add_argument("capability_id")
    bind_parser.add_argument("--goal-id", required=True)
    bind_parser.add_argument(
        "--operation",
        action="append",
        required=True,
        help="Enable one provider operation for the Goal. Repeat as needed.",
    )
    bind_parser.add_argument(
        "--state-file",
        dest="capability_state_file",
        help="Override the local extension activation state file.",
    )
    bind_parser.add_argument("--execute", action="store_true")
    bind_parser.set_defaults(capability_operation_parser=bind_parser)
    invoke_parser = capability_sub.add_parser(
        "invoke",
        help="Preview or run one external capability enabled for a Goal.",
    )
    add_subcommand_format(invoke_parser)
    invoke_parser.add_argument("capability_id")
    invoke_parser.add_argument("--operation", required=True)
    goal_binding_group = invoke_parser.add_mutually_exclusive_group(required=True)
    goal_binding_group.add_argument(
        "--goal-id",
        help="Resolve the capability binding from this Goal in the LoopX registry.",
    )
    goal_binding_group.add_argument(
        "--goal-binding-json",
        help=(
            "Compatibility/debug path to one "
            "loopx_goal_external_capability_binding_v0 object."
        ),
    )
    invoke_parser.add_argument(
        "--input-json",
        required=True,
        help="Path to one object containing context_refs and input.",
    )
    invoke_parser.add_argument(
        "--state-file",
        dest="capability_state_file",
        help="Override the local extension activation state file.",
    )
    invoke_parser.add_argument("--execute", action="store_true")
    invoke_parser.set_defaults(capability_operation_parser=invoke_parser)


def _resolve_capability_runtime_root(
    registry_path: Path,
    runtime_root_arg: str | None,
) -> Path:
    if runtime_root_arg is not None:
        if not str(runtime_root_arg).strip():
            raise ValueError("--runtime-root must be a non-empty path")
        try:
            return resolve_runtime_root(
                {}, runtime_root_arg, registry_path=registry_path
            )
        except RuntimeError as exc:
            raise ValueError(
                f"--runtime-root could not expand home directory: {exc}"
            ) from exc
    try:
        return resolve_runtime_root(
            load_registry(registry_path),
            None,
            registry_path=registry_path,
        )
    except RuntimeError as exc:
        raise ValueError(
            f"common_runtime_root could not expand home directory: {exc}"
        ) from exc


def _resolve_capability_state_file(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
) -> Path:
    explicit_state_file = getattr(args, "capability_state_file", None)
    if explicit_state_file is not None:
        if not str(explicit_state_file).strip():
            raise ValueError("--state-file must be a non-empty path")
        return _expand_path(str(explicit_state_file), "--state-file")
    return default_extension_state_file(
        _resolve_capability_runtime_root(registry_path, runtime_root_arg)
    )


def handle_capability_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    if args.command != "capability":
        return None
    if args.capability_command == "inspect":
        # Keep this explicit cold-path read out of ordinary CLI/Turn imports.
        from ..capabilities.goal_inspection import (
            inspect_goal_capabilities,
            render_goal_capabilities,
        )
    manifest_paths = tuple(getattr(args, "extension_manifest", ()))
    try:
        if args.capability_command == "inspect":
            payload = inspect_goal_capabilities(
                registry_path=registry_path,
                runtime_root=_resolve_capability_runtime_root(
                    registry_path, runtime_root_arg
                ),
                goal_id=args.goal_id,
                agent_id=args.agent_id,
                phase=args.phase,
                runtime_root_override=runtime_root_arg,
            )
            renderer = render_goal_capabilities
        elif args.capability_command in {"list", "show", "bind", "invoke"}:
            state_file = _resolve_capability_state_file(
                args,
                registry_path=registry_path,
                runtime_root_arg=runtime_root_arg,
            )
            if args.capability_command == "list":
                payload = build_capability_catalog_packet(
                    manifest_paths,
                    extension_state_file=state_file,
                )
                renderer = render_capability_catalog_markdown
            elif args.capability_command == "show":
                payload = build_capability_detail_packet(
                    args.capability_id,
                    manifest_paths,
                    extension_state_file=state_file,
                )
                renderer = render_capability_detail_markdown
            elif args.capability_command == "bind":
                payload = bind_external_capability_to_goal(
                    registry_path=registry_path,
                    state_file=state_file,
                    goal_id=args.goal_id,
                    capability_id=args.capability_id,
                    operations=args.operation,
                    execute=args.execute,
                )
                renderer = _render_external_binding
            else:
                if args.goal_binding_json == "-" and args.input_json == "-":
                    raise ValueError(
                        "Goal binding and provider input cannot both read from stdin"
                    )
                invocation_arguments: dict[str, object] = {}
                if args.goal_binding_json is not None:
                    invocation_arguments["goal_binding"] = _load_json_object(
                        args.goal_binding_json,
                        label="external capability Goal binding",
                    )
                else:
                    invocation_arguments["registry_path"] = registry_path
                    invocation_arguments["goal_id"] = args.goal_id
                payload = invoke_external_capability(
                    state_file=state_file,
                    capability_id=args.capability_id,
                    operation=args.operation,
                    provider_input=_load_json_object(
                        args.input_json,
                        label="external capability provider input",
                    ),
                    execute=args.execute,
                    **invocation_arguments,
                )
                renderer = _render_external_invocation
        else:
            raise ValueError(
                "capability requires `list`, `show`, `inspect`, `bind`, or `invoke`"
            )
    except (OSError, KeyError, RuntimeError, ValueError) as exc:
        if args.capability_command == "inspect":
            print_payload(
                {"ok": False, "read_only": True, "error": str(exc)},
                output_format(args),
                render_goal_capabilities,
            )
            return 2
        if args.capability_command in {"bind", "invoke"}:
            payload = {
                "ok": False,
                "schema_version": "loopx_external_domain_capability_error_v0",
                "status": "invalid_request",
                "error": str(exc),
            }
            renderer = (
                _render_external_binding
                if args.capability_command == "bind"
                else _render_external_invocation
            )
            print_payload(payload, output_format(args), renderer)
            return 2
        args.capability_operation_parser.error(str(exc))
    print_payload(payload, output_format(args), renderer)
    return 0

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from ..agent_onboarding import (
    SCHEMA_VERSION as AGENT_ONBOARDING_SCHEMA_VERSION,
    build_agent_onboarding_packet,
    render_agent_onboarding_markdown,
)
from ..bootstrap_command_pack import (
    SCHEMA_VERSION as BOOTSTRAP_COMMAND_PACK_SCHEMA_VERSION,
    BootstrapInputValidationError,
    GoalCapabilityUnavailable,
    build_loopx_bootstrap_command_pack,
    render_loopx_bootstrap_command_pack_markdown,
)
from ..host_loop_activation import (
    SUPPORTED_AGENT_TYPES,
    AgentTypeError,
    build_agent_type_catalog,
    render_agent_type_catalog_markdown,
)
from ..project_prompt import (
    build_codex_cli_bootstrap_message,
    build_new_project_prompt,
    render_codex_cli_bootstrap_message_markdown,
    render_new_project_prompt_markdown,
)
from ._host_thread import current_host_thread_id
from .start_goal import handle_start_goal_command

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]


def handle_new_project_prompt_command(
    args: argparse.Namespace,
    print_payload: PrintPayload,
) -> int:
    payload = build_new_project_prompt(
        project=Path(args.project),
        goal_doc=Path(args.goal_doc),
        goal_id=args.goal_id,
        objective=args.objective,
        domain=args.domain,
        adapter_kind=args.adapter_kind,
        adapter_status=args.adapter_status,
        next_probe=args.next_probe,
        spawn_allowed=bool(args.spawn_allowed),
        allowed_domains=args.allowed_domain,
        write_scope=args.write_scope,
    )
    print_payload(payload, args.format, render_new_project_prompt_markdown)
    return 0


def handle_agent_onboard_command(
    args: argparse.Namespace,
    print_payload: PrintPayload,
    *,
    runtime_root_arg: str | None = None,
    explicit_project_registry: Path | None = None,
) -> int:
    if bool(getattr(args, "list_agent_types", False)):
        print_payload(build_agent_type_catalog(), args.format, render_agent_type_catalog_markdown)
        return 0
    if not args.agent_type:
        exc = AgentTypeError(
            value=None,
            reason="--agent-type is required unless --list-agent-types is used",
            suggestions=SUPPORTED_AGENT_TYPES,
        )
        print_payload(exc.to_payload(), args.format, render_agent_onboarding_markdown)
        return 2
    try:
        payload = build_agent_onboarding_packet(
            project=Path(args.project),
            agent_type=args.agent_type,
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            cli_bin=args.cli_bin,
            task_text=args.task_text,
            available_capabilities=args.available_capabilities,
            runtime_root_arg=runtime_root_arg,
            explicit_project_registry=explicit_project_registry,
        )
    except AgentTypeError as exc:
        print_payload(exc.to_payload(), args.format, render_agent_onboarding_markdown)
        return 2
    except BootstrapInputValidationError as exc:
        payload = {
            "ok": False,
            "schema_version": AGENT_ONBOARDING_SCHEMA_VERSION,
            "error": str(exc),
        }
        print_payload(payload, args.format, render_agent_onboarding_markdown)
        return 2
    print_payload(payload, args.format, render_agent_onboarding_markdown)
    return 0


def handle_loopx_bootstrap_command_pack_command(
    args: argparse.Namespace,
    print_payload: PrintPayload,
    *,
    runtime_root_arg: str | None = None,
    explicit_project_registry: Path | None = None,
) -> int:
    try:
        payload = build_loopx_bootstrap_command_pack(
            project=Path(args.project),
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            thread_id=current_host_thread_id(args),
            new_peer=bool(getattr(args, "new_peer", False)),
            cli_bin=args.cli_bin,
            host_surface=args.host_surface,
            goal_text=args.goal_text,
            available_capabilities=args.available_capabilities,
            capability_route=args.capability_route,
            fine_grained=bool(args.fine_grained),
            runtime_root_arg=runtime_root_arg,
            explicit_project_registry=explicit_project_registry,
        )
    except (GoalCapabilityUnavailable, BootstrapInputValidationError) as exc:
        payload = {
            "ok": False,
            "schema_version": BOOTSTRAP_COMMAND_PACK_SCHEMA_VERSION,
            "error": str(exc),
        }
        if bool(getattr(args, "message_only", False)):
            print(str(exc))
        else:
            print_payload(payload, args.format, lambda value: str(value["error"]))
        return 2
    if bool(getattr(args, "message_only", False)):
        print(str(payload.get("message") or ""))
        return 0
    print_payload(payload, args.format, render_loopx_bootstrap_command_pack_markdown)
    return 0


def handle_codex_cli_bootstrap_message_command(
    args: argparse.Namespace,
    print_payload: PrintPayload,
) -> int:
    try:
        payload = build_codex_cli_bootstrap_message(
            project=Path(args.project),
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            cli_bin=args.cli_bin,
        )
    except ValueError as exc:
        # The rendered commands name the selected default registry; report a route
        # that cannot be selected the same way registry resolution does.
        raise SystemExit(str(exc)) from exc
    if bool(getattr(args, "message_only", False)):
        print(str(payload.get("message") or ""))
        return 0
    print_payload(payload, args.format, render_codex_cli_bootstrap_message_markdown)
    return 0


def handle_starter_bootstrap_command(
    args: argparse.Namespace,
    print_payload: PrintPayload,
) -> int | None:
    handlers: dict[str, Callable[[argparse.Namespace, PrintPayload], int]] = {
        "agent-onboard": handle_agent_onboard_command,
        "bootstrap-command-pack": handle_loopx_bootstrap_command_pack_command,
        "start-goal": handle_start_goal_command,
        "new-project-prompt": handle_new_project_prompt_command,
        "codex-cli-bootstrap-message": handle_codex_cli_bootstrap_message_command,
    }
    handler = handlers.get(str(getattr(args, "command", "")))
    if handler is None:
        return None
    if handler is handle_start_goal_command:
        return handler(args, print_payload, runtime_root_arg=args.runtime_root)
    if handler is handle_loopx_bootstrap_command_pack_command:
        return handler(args, print_payload, runtime_root_arg=args.runtime_root)
    if handler is handle_agent_onboard_command:
        return handler(args, print_payload, runtime_root_arg=args.runtime_root)
    return handler(args, print_payload)

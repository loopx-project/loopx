from __future__ import annotations

import argparse
import importlib
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..bootstrap_command_pack import (
        BootstrapInputValidationError,
        GoalCapabilityUnavailable,
        build_start_goal_guided_packet,
        build_start_goal_host_surface_selection_packet,
        render_start_goal_guided_markdown,
    )
    from ..control_plane.effect_runtime import (
        EffectRuntimeNodeProbeError,
        EffectRuntimeStartupError,
        MINIMUM_NODE_VERSION_TEXT,
    )
    from ..control_plane.runtime.node_probe import node_probe_remediation
    from ._host_thread import current_host_thread_id

START_GOAL_CAPABILITY_ROUTES = ("issue-fix",)
START_GOAL_HOST_SURFACES = (
    "codex-app",
    "trae_app",
    "codex-app-ssh",
    "codex-ide-plugin",
    "codex-cli-tui",
    "claude-code",
    "opencode",
    "opencode2",
    "traex-cli",
    "pi",
    "gemini-cli",
    "cursor-agent",
    "zcode",
    "agy",
    "antigravity-app",
    "kiro-cli",
    "deepseek-harness",
    "deepseek-harness-native",
    "shell",
    "other-agent",
)

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "BootstrapInputValidationError": (
        "..bootstrap_command_pack",
        "BootstrapInputValidationError",
    ),
    "GoalCapabilityUnavailable": (
        "..bootstrap_command_pack",
        "GoalCapabilityUnavailable",
    ),
    "build_start_goal_guided_packet": (
        "..bootstrap_command_pack",
        "build_start_goal_guided_packet",
    ),
    "build_start_goal_host_surface_selection_packet": (
        "..bootstrap_command_pack",
        "build_start_goal_host_surface_selection_packet",
    ),
    "render_start_goal_guided_markdown": (
        "..bootstrap_command_pack",
        "render_start_goal_guided_markdown",
    ),
    "EffectRuntimeNodeProbeError": (
        "..control_plane.effect_runtime",
        "EffectRuntimeNodeProbeError",
    ),
    "EffectRuntimeStartupError": (
        "..control_plane.effect_runtime",
        "EffectRuntimeStartupError",
    ),
    "MINIMUM_NODE_VERSION_TEXT": (
        "..control_plane.effect_runtime",
        "MINIMUM_NODE_VERSION_TEXT",
    ),
    "node_probe_remediation": (
        "..control_plane.runtime.node_probe",
        "node_probe_remediation",
    ),
    "current_host_thread_id": ("._host_thread", "current_host_thread_id"),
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

_CAPABILITY_ROUTE_SWITCH = "--capability-route"
_FINE_GRAINED_SWITCH = "--fine-grained"
_NEW_PEER_SWITCH = "--new-peer"
_CAPABILITY_ROUTE_PREFIX = re.compile(
    r"\A--capability-route(?:=(?P<equals>\S+)|\s+(?P<spaced>\S+))"
    r"(?P<remainder>[\s\S]*)\Z"
)
_FINE_GRAINED_PREFIX = re.compile(r"\A--fine-grained(?P<remainder>(?:\s[\s\S]*)?)\Z")
_NEW_PEER_PREFIX = re.compile(r"\A--new-peer(?P<remainder>(?:\s[\s\S]*)?)\Z")
_CODEX_APP_SSH_HOST_SURFACE = "codex-app-ssh"
_SSH_TRANSPORT_ENV_VARS = ("SSH_CONNECTION", "SSH_CLIENT")

_EFFECT_RUNTIME_STARTUP_REMEDIATION_BY_CODE = {
    "startup_lock_timeout": (
        "Another LoopX TypeScript control-plane runtime may be starting. Run "
        "`loopx doctor --deep`, wait for the active startup to settle, and retry "
        "`loopx start-goal --guided`."
    ),
    "runtime_launch_failed": (
        "Run `loopx doctor --deep` and retry `loopx start-goal --guided`. If the "
        "runtime still cannot start, repair or reinstall LoopX."
    ),
    "runtime_exited_before_ready": (
        "Run `loopx doctor --deep` and retry `loopx start-goal --guided`. If the "
        "runtime exits again, repair or reinstall LoopX."
    ),
    "runtime_startup_timeout": (
        "Run `loopx doctor --deep` and retry `loopx start-goal --guided`. If "
        "startup continues to time out, repair or reinstall LoopX."
    ),
    "runtime_request_failed": (
        "Run `loopx doctor --deep` and retry `loopx start-goal --guided`. If "
        "requests continue to fail, repair or reinstall LoopX."
    ),
}
_EFFECT_RUNTIME_STARTUP_DEFAULT_REMEDIATION = (
    "Run `loopx doctor --deep` and retry `loopx start-goal --guided`. If the "
    "TypeScript control-plane runtime remains unavailable, repair or reinstall LoopX."
)


def _effect_runtime_startup_recommended_action(
    diagnostic_code: str,
    message: str,
    *,
    guided: bool,
) -> str:
    _ensure_lazy_exports("node_probe_remediation")
    node_action = node_probe_remediation(diagnostic_code)
    if not guided:
        action = node_action or "Check the Node.js launcher on PATH, then run `loopx doctor --deep`."
        return f"{action} Then repeat the original command."
    if node_action is not None:
        return f"{node_action} Then retry `loopx start-goal --guided`."
    if diagnostic_code == "invalid_idle_timeout":
        # The TypeScript runtime owns the idle-timeout validation rules and
        # publishes them as the typed startup message, so the projection must
        # reuse that message rather than restate the accepted range here.
        return f"{message} Then retry `loopx start-goal --guided`."
    return _EFFECT_RUNTIME_STARTUP_REMEDIATION_BY_CODE.get(
        diagnostic_code,
        _EFFECT_RUNTIME_STARTUP_DEFAULT_REMEDIATION,
    )


def _effect_runtime_startup_failure_payload(
    exc: EffectRuntimeStartupError,
    *,
    guided: bool = True,
) -> dict[str, object]:
    _ensure_lazy_exports("MINIMUM_NODE_VERSION_TEXT", "node_probe_remediation")
    diagnostic_code = getattr(exc, "diagnostic_code", "runtime_startup_failed")
    payload: dict[str, object] = {
        "ok": False,
        "error": "LoopX TypeScript control-plane runtime is unavailable" if guided else str(exc),
        "diagnostic_code": diagnostic_code,
        "runtime_requirement": {
            "runtime": "node",
            "minimum_node_version": MINIMUM_NODE_VERSION_TEXT,
            "required_for": ["start-goal", "control_plane"],
        },
        "recommended_action": _effect_runtime_startup_recommended_action(
            diagnostic_code,
            str(exc),
            guided=guided,
        ),
    }
    if guided:
        payload["schema_version"] = "loopx_start_goal_guided_v0"
    return payload


def _render_start_goal_markdown(payload: dict[str, object], *, guided: bool = True) -> str:
    if payload.get("ok") is not False:
        message = payload.get("message")
        if isinstance(message, str):
            return message
        _ensure_lazy_exports("render_start_goal_guided_markdown")
        return render_start_goal_guided_markdown(payload)
    heading = "# Guided Start Goal" if guided else "# Start Goal"
    lines = [heading, "", f"- error: `{payload.get('error')}`"]
    for field in (
        "error_code",
        "diagnostic_code",
        "recommended_action",
        "suggested_command",
    ):
        value = payload.get(field)
        if not value:
            continue
        rendered = value if field == "recommended_action" else f"`{value}`"
        lines.append(f"- {field}: {rendered}")
    return "\n".join(lines) + "\n"


def _host_surface_environment_mismatch_payload(
    *,
    host_surface: str | None,
    cli_bin: str,
) -> dict[str, object] | None:
    if host_surface != "codex-app" or not os.environ.get("CODEX_THREAD_ID"):
        return None
    ssh_evidence = [
        variable for variable in _SSH_TRANSPORT_ENV_VARS if os.environ.get(variable)
    ]
    if not ssh_evidence:
        return None
    return {
        "ok": False,
        "schema_version": "loopx_start_goal_guided_v0",
        "error_code": "host_surface_environment_mismatch",
        "error": "Selected Codex App host surface conflicts with the detected SSH runtime",
        "blocked_by": "host_surface_environment_mismatch",
        "host_surface_environment_gate": {
            "schema_version": "loopx_host_surface_environment_gate_v0",
            "state": "blocked",
            "requested_host_surface": host_surface,
            "detected_runtime": "codex-app-over-ssh",
            "required_host_surface": _CODEX_APP_SSH_HOST_SURFACE,
            "evidence_env_vars": ["CODEX_THREAD_ID", *ssh_evidence],
        },
        "recommended_action": (
            "Rerun the same command with `--host-surface codex-app-ssh`. "
            "That profile emits the visible Goal task body through "
            "`codex_app_ssh_goal` instead of requesting desktop heartbeat automation."
        ),
        "suggested_command": (
            f"{cli_bin} start-goal --guided --host-surface codex-app-ssh ..."
        ),
        "safety_contract": {
            "writes_registry": False,
            "activates_host_loop": False,
        },
    }


def add_capability_route_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--capability-route",
        choices=START_GOAL_CAPABILITY_ROUTES,
        help=(
            "Explicit product capability route for this goal start. Goal text never "
            "selects a capability route."
        ),
    )


def register_start_goal_command(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    start_goal_parser = subparsers.add_parser(
        "start-goal",
        help="Preview a guided goal or execute its first checked task locally.",
    )
    start_mode = start_goal_parser.add_mutually_exclusive_group()
    start_mode.add_argument(
        "--guided",
        action="store_true",
        help="Render the guided read-only transaction packet.",
    )
    start_mode.add_argument(
        "--execute",
        action="store_true",
        help="Start one checked task in a fresh local project with an independent check.",
    )
    start_goal_parser.add_argument(
        "--retry-failed-turn",
        action="store_true",
        help="With the original --execute request, resume its saved first Turn without rerunning the worker.",
    )
    start_goal_parser.add_argument(
        "--host",
        dest="execution_host",
        choices=("codex-cli", "generic-cli"),
        help="Executor for --execute. Select codex-cli to use the installed Codex CLI.",
    )
    write_mode = start_goal_parser.add_mutually_exclusive_group()
    write_mode.add_argument(
        "--write-dir",
        help="Project-relative directory the first Codex task may write. The check runs independently.",
    )
    write_mode.add_argument(
        "--codex-controller-worker-preview", type=Path, metavar="WORKSPACE_SUBDIR",
        help="Run the first checked Codex task with two fresh roles in this existing project subdirectory.",
    )
    start_goal_parser.add_argument(
        "--timeout-seconds", type=float,
        help="Required positive execution deadline for the opt-in two-role first task.",
    )
    start_goal_parser.add_argument(
        "--host-adapter-command-json",
        help="Approved JSON argv for a v1 generic CLI adapter when executing the first task.",
    )
    start_goal_parser.add_argument(
        "--validation-command-json",
        help="Approved JSON argv for a separate independent check when executing the first task.",
    )
    start_goal_parser.add_argument("--project", default=".", help="Project directory to inspect.")
    start_goal_parser.add_argument("--goal-id", help="Goal id. Defaults to <project-name>-goal.")
    start_goal_parser.add_argument(
        "--display-name",
        help=(
            "Public display title for the goal. When omitted, a public-safe title "
            "is derived from the goal text; the project name only remains as a fallback."
        ),
    )
    start_goal_parser.add_argument(
        "--agent-id",
        help=(
            "Explicit registered LoopX identity for an ongoing session or exact "
            "user-requested takeover. When omitted, a bound thread identity is reused "
            "when available; otherwise new onboarding defaults to fresh registration."
        ),
    )
    start_goal_parser.add_argument(
        "--thread-id",
        help=(
            "Stable opaque host thread id used to reuse the bound agent lane. "
            "Codex App defaults to CODEX_THREAD_ID, Trae App to "
            "TRAECLI_THREAD_ID, and Antigravity to ANTIGRAVITY_CONVERSATION_ID "
            "(or <user_information> Conversation ID) when available."
        ),
    )
    start_goal_parser.add_argument(
        "--new-peer",
        action="store_true",
        help="Explicitly request a fresh agent identity for this host thread.",
    )
    start_goal_parser.add_argument(
        "--cli-bin",
        default="loopx",
        help="LoopX CLI binary name embedded in generated commands.",
    )
    start_goal_parser.add_argument(
        "--host-surface",
        choices=START_GOAL_HOST_SURFACES,
        help=(
            "Exact host surface that will own loop activation after todo writeback. "
            "When omitted, start-goal returns a read-only host selection gate."
        ),
    )
    start_goal_parser.add_argument(
        "--available-capability",
        dest="available_capabilities",
        action="append",
        help="Capability available in this host loop. Repeat for multiple capabilities.",
    )
    add_capability_route_argument(start_goal_parser)
    start_goal_parser.add_argument(
        "--fine-grained",
        action="store_true",
        help=(
            "Persist fine-grained planning for this goal: small verifiable checkpoint "
            "Todos executed in coherent evidence-driven turn slices."
        ),
    )
    goal_input_group = start_goal_parser.add_mutually_exclusive_group(required=True)
    goal_input_group.add_argument(
        "--goal-text",
        help="Exact goal text to plan before todo writeback.",
    )
    goal_input_group.add_argument(
        "--slash-command-arguments",
        help=(
            "Complete visible /loopx arguments. The CLI consumes optional leading "
            "--fine-grained, --new-peer and --capability-route switches and treats "
            "the remainder as goal text. "
            "Use --slash-command-arguments='<arguments>' when the value begins with --."
        ),
    )
    start_goal_parser.add_argument(
        "--include-command-pack-detail",
        action="store_true",
        help=(
            "Include the complete nested bootstrap command pack. The default guided "
            "projection keeps the actionable transaction and advertises this cold path."
        ),
    )


def _resolve_start_goal_input(
    args: argparse.Namespace,
) -> tuple[str, str | None, bool, bool]:
    raw_arguments = getattr(args, "slash_command_arguments", None)
    capability_route = getattr(args, "capability_route", None)
    fine_grained = bool(getattr(args, "fine_grained", False))
    new_peer = bool(getattr(args, "new_peer", False))
    if raw_arguments is None:
        return str(args.goal_text), capability_route, fine_grained, new_peer
    if capability_route is not None:
        raise ValueError(
            "--slash-command-arguments cannot be combined with --capability-route; "
            "the raw argument string already owns the optional route switch"
        )
    if fine_grained:
        raise ValueError(
            "--slash-command-arguments cannot be combined with --fine-grained; "
            "the raw argument string already owns leading switches"
        )
    normalized = str(raw_arguments).strip()
    if not normalized:
        raise ValueError("--slash-command-arguments must contain goal text")
    route = None
    parsed_fine_grained = False
    parsed_new_peer = new_peer
    last_switch = None
    remainder = normalized
    while True:
        if remainder.startswith(_FINE_GRAINED_SWITCH):
            match = _FINE_GRAINED_PREFIX.fullmatch(remainder)
            if match is None:
                raise ValueError(
                    "malformed leading --fine-grained in --slash-command-arguments"
                )
            if parsed_fine_grained:
                raise ValueError("duplicate leading --fine-grained switch")
            parsed_fine_grained = True
            last_switch = _FINE_GRAINED_SWITCH
            remainder = str(match.group("remainder") or "").strip()
            continue
        if remainder.startswith(_NEW_PEER_SWITCH):
            match = _NEW_PEER_PREFIX.fullmatch(remainder)
            if match is None:
                raise ValueError(
                    "malformed leading --new-peer in --slash-command-arguments"
                )
            if parsed_new_peer:
                raise ValueError("duplicate leading --new-peer switch")
            parsed_new_peer = True
            last_switch = _NEW_PEER_SWITCH
            remainder = str(match.group("remainder") or "").strip()
            continue
        if remainder.startswith(_CAPABILITY_ROUTE_SWITCH):
            match = _CAPABILITY_ROUTE_PREFIX.fullmatch(remainder)
            if match is None:
                raise ValueError(
                    "malformed leading --capability-route in --slash-command-arguments"
                )
            if route is not None:
                raise ValueError("duplicate leading --capability-route switch")
            route = str(match.group("equals") or match.group("spaced") or "")
            last_switch = _CAPABILITY_ROUTE_SWITCH
            if route not in START_GOAL_CAPABILITY_ROUTES:
                raise ValueError(
                    "unsupported --capability-route; expected one of: "
                    + ", ".join(START_GOAL_CAPABILITY_ROUTES)
                )
            remainder = str(match.group("remainder") or "").strip()
            continue
        break
    goal_text = remainder
    if not goal_text:
        if last_switch == _CAPABILITY_ROUTE_SWITCH:
            raise ValueError(
                "--slash-command-arguments must contain goal text after --capability-route"
            )
        if last_switch == _NEW_PEER_SWITCH:
            raise ValueError(
                "--slash-command-arguments must contain goal text after --new-peer"
            )
        raise ValueError(
            "--slash-command-arguments must contain goal text after --fine-grained"
        )
    return goal_text, route, parsed_fine_grained, parsed_new_peer


def handle_start_goal_command(
    args: argparse.Namespace,
    print_payload: PrintPayload,
    *,
    runtime_root_arg: str | None = None,
    explicit_registry: Path | None = None,
) -> int:
    _ensure_lazy_exports(
        "BootstrapInputValidationError",
        "GoalCapabilityUnavailable",
        "build_start_goal_guided_packet",
        "build_start_goal_host_surface_selection_packet",
        "render_start_goal_guided_markdown",
        "EffectRuntimeNodeProbeError",
        "EffectRuntimeStartupError",
        "current_host_thread_id",
    )
    if getattr(args, "execute", False):
        from .start_goal_managed import execute_managed_start, render_managed_start_markdown

        try:
            payload = execute_managed_start(args, runtime_root_arg=runtime_root_arg,
                                            explicit_registry=explicit_registry)
        except EffectRuntimeNodeProbeError as exc:
            payload = _effect_runtime_startup_failure_payload(exc, guided=False)
        except (OSError, RuntimeError, ValueError) as exc:
            payload = {"ok": False, "error": str(exc)}
        else:
            print_payload(payload, args.format, render_managed_start_markdown)
            return 0 if payload["ok"] else 1
        print_payload(payload, args.format, lambda failure: _render_start_goal_markdown(failure, guided=False))
        return 1
    if getattr(args, "retry_failed_turn", False) or any(getattr(args, name, None) is not None for name in (
        "execution_host", "host_adapter_command_json", "validation_command_json", "write_dir",
        "codex_controller_worker_preview", "timeout_seconds",
    )):
        print_payload({"ok": False, "error": "Host, check and retry options require start-goal --execute."},
                      args.format, _render_start_goal_markdown)
        return 2
    if not bool(getattr(args, "guided", False)):
        payload = {
            "ok": False,
            "schema_version": "loopx_start_goal_guided_v0",
            "error": "`loopx start-goal` requires --guided or --execute",
            "suggested_command": "loopx start-goal --guided --goal-text '<goal text>'",
        }
        print_payload(payload, args.format, _render_start_goal_markdown)
        return 2
    try:
        goal_text, capability_route, fine_grained, new_peer = _resolve_start_goal_input(
            args
        )
    except ValueError as exc:
        payload = {
            "ok": False,
            "schema_version": "loopx_start_goal_guided_v0",
            "error": str(exc),
            "suggested_command": (
                "loopx start-goal --guided "
                "--slash-command-arguments='<exact /loopx arguments>'"
            ),
        }
        print_payload(payload, args.format, _render_start_goal_markdown)
        return 2
    host_surface_mismatch = _host_surface_environment_mismatch_payload(
        host_surface=args.host_surface,
        cli_bin=args.cli_bin,
    )
    if host_surface_mismatch is not None:
        print_payload(host_surface_mismatch, args.format, _render_start_goal_markdown)
        return 2
    display_name = args.display_name
    try:
        if not args.host_surface:
            payload = build_start_goal_host_surface_selection_packet(
                project=Path(args.project),
                goal_id=args.goal_id,
                agent_id=args.agent_id,
                thread_id=current_host_thread_id(args),
                new_peer=new_peer,
                cli_bin=args.cli_bin,
                goal_text=goal_text,
                available_capabilities=args.available_capabilities,
                capability_route=capability_route,
                fine_grained=fine_grained,
                include_command_pack_detail=bool(args.include_command_pack_detail),
                display_name=display_name,
                runtime_root_arg=runtime_root_arg,
            )
        else:
            payload = build_start_goal_guided_packet(
                project=Path(args.project),
                goal_id=args.goal_id,
                agent_id=args.agent_id,
                thread_id=current_host_thread_id(args),
                new_peer=new_peer,
                cli_bin=args.cli_bin,
                host_surface=args.host_surface,
                goal_text=goal_text,
                available_capabilities=args.available_capabilities,
                capability_route=capability_route,
                fine_grained=fine_grained,
                include_command_pack_detail=bool(args.include_command_pack_detail),
                runtime_root_arg=runtime_root_arg,
                display_name=display_name,
            )
    except (GoalCapabilityUnavailable, BootstrapInputValidationError) as exc:
        payload = {
            "ok": False,
            "schema_version": "loopx_start_goal_guided_v0",
            "error": str(exc),
        }
        print_payload(payload, args.format, _render_start_goal_markdown)
        return 2
    except EffectRuntimeStartupError as exc:
        payload = _effect_runtime_startup_failure_payload(exc)
        print_payload(payload, args.format, _render_start_goal_markdown)
        return 1
    print_payload(payload, args.format, _render_start_goal_markdown)
    return 0

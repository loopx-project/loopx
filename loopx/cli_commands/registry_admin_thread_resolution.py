from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from ..control_plane.effect_runtime import effect_runtime_result
from ..global_registry import same_source_registry
from ..history import load_registry
from ..registry import registry_goals
from ..thread_agent_binding import (
    THREAD_BINDING_RESOLUTION_SCHEMA_VERSION,
    ThreadBindingRequestError,
    resolve_registry_thread_agent_binding,
)
from .support_control_registry import explicit_global_registry


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]

REGISTRY_THREAD_RESOLUTION_COMMANDS = {"resolve-agent-thread", "resolve-peer-route"}


def _render_thread_binding_resolution_markdown(payload: dict[str, object]) -> str:
    lines = [
        "# LoopX Host Thread Binding",
        "",
        f"- ok: `{payload.get('ok')}`",
        f"- status: `{payload.get('status')}`",
        f"- host_surface: `{payload.get('host_surface')}`",
        f"- thread_id: `{payload.get('thread_id')}`",
    ]
    if payload.get("goal_id"):
        lines.append(f"- goal_id: `{payload.get('goal_id')}`")
    if payload.get("agent_id"):
        lines.append(f"- agent_id: `{payload.get('agent_id')}`")
    locator = payload.get("session_locator")
    if isinstance(locator, dict) and locator.get("authority"):
        lines.append(f"- locator_authority: `{locator.get('authority')}`")
    if payload.get("error_kind"):
        lines.append(f"- error_kind: `{payload.get('error_kind')}`")
    if payload.get("error"):
        lines.extend(["", str(payload["error"])])
    return "\n".join(lines)


def register_registry_thread_resolution_command(
    subparsers: argparse._SubParsersAction,
) -> None:
    parser = subparsers.add_parser(
        "resolve-agent-thread",
        help=(
            "Resolve one exact host thread or copied Codex task deep link across "
            "the current project registry."
        ),
    )
    reference = parser.add_mutually_exclusive_group(required=True)
    reference.add_argument(
        "--thread-id", help="Stable opaque host thread id."
    )
    reference.add_argument(
        "--thread-link",
        help=(
            "Canonical Codex (codex://threads/<id>), Antigravity (conversation://<id>), "
            "or LoopX managed-runtime (loopx://sessions/<id>) deep link."
        ),
    )
    parser.add_argument(
        "--host-surface",
        help=(
            "Exact host surface token. Required with --thread-id; optional with "
            "--thread-link to narrow project-local Codex-family lookup."
        ),
    )
    peer = subparsers.add_parser(
        "resolve-peer-route",
        help="Preview the exact observed host task for an existing registered peer.",
    )
    peer.add_argument("--goal-id", required=True)
    peer.add_argument("--agent-id", required=True)
    peer.add_argument(
        "--thread-link",
        help=(
            "Explicit Codex, Antigravity, or LoopX managed-runtime deep link "
            "when several bindings exist."
        ),
    )
    peer.add_argument(
        "--host-surface",
        help="Narrow route resolution to one host surface (e.g. managed_runtime, codex-app, agy).",
    )


def _render_peer_route_markdown(payload: dict[str, object]) -> str:
    lines = [
        "# LoopX Peer Host Route",
        "",
        f"- status: `{payload.get('status')}`",
        f"- reason: `{payload.get('reason')}`",
        f"- candidate_count: `{payload.get('candidate_count')}`",
        f"- host_delivery: `{payload.get('host_delivery')}`",
    ]
    selected = payload.get("selected_route")
    if isinstance(selected, dict):
        lines.append(f"- selected_host_surface: `{selected.get('host_surface')}`")
        lines.append(f"- selected_thread_id: `{selected.get('thread_id')}`")
    managed = payload.get("managed_runtime")
    if isinstance(managed, dict):
        lines.append(f"- managed_session_status: `{managed.get('session_status')}`")
        lines.append(f"- managed_continue_goal: `{managed.get('continue_goal')}`")
    return "\n".join(lines)


def handle_registry_thread_resolution_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    print_payload: PrintPayload,
) -> int | None:
    if args.command not in REGISTRY_THREAD_RESOLUTION_COMMANDS:
        return None
    if args.command == "resolve-peer-route":
        from ..control_plane.collaboration.peer_host_route import (
            resolve_peer_host_route,
        )

        try:
            payload = resolve_peer_host_route(
                registry_path,
                goal_id=args.goal_id,
                agent_id=args.agent_id,
                thread_link=args.thread_link,
                host_surface=args.host_surface,
                runtime_root=getattr(args, "runtime_root", None),
            )
        except (OSError, ValueError):
            payload = {
                "ok": False,
                "status": "unavailable",
                "reason": "registry_unavailable",
                "selected_route": None,
                "host_delivery": "not_attempted",
            }
        print_payload(payload, args.format, _render_peer_route_markdown)
        return 0 if payload.get("ok") else 1
    host_surface = args.host_surface
    try:
        payload = resolve_registry_thread_agent_binding(
            registry_path=registry_path,
            host_surface=host_surface,
            thread_id=args.thread_id,
            thread_link=args.thread_link,
            runtime_root=getattr(args, "runtime_root", None),
        )
    except Exception as exc:
        invalid_request = isinstance(exc, ThreadBindingRequestError)
        payload = {
            "ok": False,
            "schema_version": THREAD_BINDING_RESOLUTION_SCHEMA_VERSION,
            "host_surface": None if invalid_request else host_surface,
            "thread_id": None if invalid_request else args.thread_id,
            "session_locator": None,
            "status": "unavailable",
            "goal_id": None,
            "agent_id": None,
            "matches": [],
            "error_kind": (
                "thread_agent_binding_invalid_request"
                if invalid_request
                else "thread_agent_binding_resolution_failed"
            ),
            "error": (
                "thread binding request is invalid"
                if invalid_request
                else "thread binding authority could not be read"
            ),
        }
    print_payload(payload, args.format, _render_thread_binding_resolution_markdown)
    return 0 if payload.get("ok") else 1


class BindingRouteError(ValueError):
    def __init__(self, error_kind: str, message: str) -> None:
        super().__init__(message)
        self.error_kind = error_kind


def _registry_goal_fact(path: Path, goal_id: str) -> tuple[bool, dict[str, object] | None, bool]:
    if not path.exists():
        return False, None, False
    payload = load_registry(path)
    goal = next((item for item in registry_goals(payload) if item.get("id") == goal_id), None)
    return True, goal, bool(payload.get("common_runtime_root"))


def resolve_thread_binding_target(
    *,
    args: argparse.Namespace,
    registry_path: Path,
    registry_was_supplied: bool,
) -> tuple[Path, Path, bool]:
    """Gather registry facts and delegate target-routing + error classification to TS control plane."""
    raw_registry = getattr(args, "registry", None)
    explicit_registry = registry_was_supplied and str(raw_registry or "") != "@host-global"
    global_path = explicit_global_registry(
        args.runtime_root,
        registry_path=registry_path if explicit_registry else None,
    )
    global_resolved = global_path.expanduser().resolve()
    invoked_resolved = registry_path.expanduser().resolve()

    is_explicit_other = explicit_registry and invoked_resolved != global_resolved
    invoked_exists, invoked_goal, invoked_has_common = (
        _registry_goal_fact(invoked_resolved, args.goal_id)
        if is_explicit_other
        else (False, None, False)
    )
    optional_global_probe = (
        is_explicit_other and not args.runtime_root and not invoked_has_common
    )
    try:
        global_exists, global_goal, _ = _registry_goal_fact(global_resolved, args.goal_id)
    except (OSError, ValueError):
        if not optional_global_probe:
            raise
        global_exists, global_goal = False, None
    global_goal_matches_invoked = (
        isinstance(global_goal, dict)
        and same_source_registry(
            global_goal,
            {"source_registry": str(invoked_resolved)},
        )
    )
    use_global_source = not is_explicit_other
    raw_source = global_goal.get("source_registry") if use_global_source and isinstance(global_goal, dict) else None
    raw_repo = global_goal.get("repo") if use_global_source and isinstance(global_goal, dict) else None
    source_resolved = Path(str(raw_source)).expanduser().resolve() if raw_source else None
    repo_resolved = Path(str(raw_repo)).expanduser().resolve() if raw_repo else None
    can_read_source = (
        source_resolved is not None
        and source_resolved != global_resolved
        and repo_resolved is not None
        and source_resolved.name == "registry.json"
        and source_resolved.parent.name == ".loopx"
        and source_resolved.is_relative_to(repo_resolved)
    )
    source_exists, source_goal, _ = (
        _registry_goal_fact(source_resolved, args.goal_id)
        if can_read_source and source_resolved is not None
        else (False, None, False)
    )

    decision = effect_runtime_result(
        "goal.thread_binding.route.decide",
        {
            "goal_id": str(args.goal_id),
            "explicit_registry": explicit_registry,
            "has_runtime_root": bool(args.runtime_root),
            "invoked_registry_path": str(invoked_resolved),
            "global_registry_path": str(global_resolved),
            "invoked_registry_exists": invoked_exists,
            "invoked_has_goal": invoked_goal is not None,
            "invoked_has_common_runtime_root": invoked_has_common,
            "global_registry_exists": global_exists,
            "global_has_goal": global_goal is not None,
            "global_goal_matches_invoked_registry": global_goal_matches_invoked,
            "source_registry_path": str(source_resolved) if source_resolved is not None else None,
            "goal_repo_path": str(repo_resolved) if repo_resolved is not None else None,
            "source_registry_exists": source_exists,
            "source_has_goal": source_goal is not None,
        },
    )
    if decision.get("kind") != "route":
        raise BindingRouteError(
            str(decision.get("error_kind") or "bind_failed"),
            str(decision.get("error") or f"{args.goal_id}: unable to resolve thread binding registry"),
        )
    return (
        Path(str(decision["target_registry"])),
        global_path,
        bool(decision.get("sync_to_global")),
    )

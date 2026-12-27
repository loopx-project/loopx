from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Mapping
from pathlib import Path

from ..agent_registry import agent_registration_tokens, normalize_registered_agents
from ..capabilities.multi_subagent import (
    apply_codex_subagent_capacity,
    plan_codex_subagent_capacity,
)
from ..configure_goal import configure_goal, render_configure_goal_markdown
from ..control_plane.effect_runtime import effect_runtime_result
from ..control_plane.goals.activation import goal_is_stopped
from ..control_plane.goals.configure_goal_service import (
    configure_goal_with_global_sync,
)
from ..control_plane.projects.registry_codec import project_registry_transaction
from ..control_plane.runtime.runtime_projection_route import resolve_goal_source_runtime_route
from ..file_lock import lock_timeout_error_fields
from ..global_registry import same_source_registry, sync_project_registry_to_global
from ..history import load_registry
from ..paths import global_registry_path
from ..registry import registry_goals
from ..registry_writability import probe_registry_write_path
from ..thread_agent_binding import (
    AgentNotRegisteredError,
    bind_thread_agent_in_registry,
    resolve_thread_agent_binding,
    unbind_thread_agent_in_registry,
)
from .goal_lifecycle import (
    handle_goal_lifecycle_command,
    register_goal_lifecycle_command,
)
from .goal_actions import handle_goal_actions_command, register_goal_actions_command
from .registry_admin_configure import register_configure_goal_command
from .registry_admin_lifecycle import (
    REGISTRY_LIFECYCLE_COMMANDS,
    handle_registry_lifecycle_command,
    register_registry_lifecycle_commands,
)
from .registry_admin_peer import render_register_agent_markdown


from .registry_admin_thread_resolution import (
    REGISTRY_THREAD_RESOLUTION_COMMANDS,
    handle_registry_thread_resolution_command,
    register_registry_thread_resolution_command,
)
from .registry_authority import (
    REGISTRY_AUTHORITY_COMMANDS,
    handle_registry_authority_command,
    register_registry_authority_commands,
)
from .support_control_registry import explicit_global_registry

def _pr_review_agent_order_pair(value: str) -> tuple[str, str | None]:
    agent, separator, direction = value.partition("=")
    if not separator or not agent or direction not in {"forward", "reverse", "inherit"}:
        raise ValueError("--pr-review-agent-order requires AGENT=forward|reverse|inherit")
    return agent, None if direction == "inherit" else direction


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]

REGISTRY_ADMIN_COMMANDS = {
    "configure-goal",
    "goal-lifecycle",
    "goal-actions",
    "register-agent",
    "resolve-agent-thread",
    "bind-agent-thread",
    "unbind-agent-thread",
} | REGISTRY_AUTHORITY_COMMANDS | REGISTRY_THREAD_RESOLUTION_COMMANDS | REGISTRY_LIFECYCLE_COMMANDS


def _registry_goal(path: Path, goal_id: str) -> dict[str, object]:
    payload = load_registry(path)
    goal = next((item for item in registry_goals(payload) if item.get("id") == goal_id), None)
    if goal is None:
        raise ValueError(f"{goal_id}: registry does not contain the goal: {path}")
    return goal


def _goal_registered_agents(goal: dict[str, object]) -> list[str]:
    coordination = goal.get("coordination") if isinstance(goal.get("coordination"), dict) else {}
    return normalize_registered_agents(coordination.get("registered_agents"))


def _fresh_agent_collision_payload(
    *,
    execute: bool,
    goal_id: str,
    global_path: Path,
    source_registry_path: Path,
    existing_agents: list[str],
    requested_agents: list[str],
    collisions: list[str],
) -> dict[str, object]:
    return {
        "ok": False,
        "dry_run": not execute,
        "execute": execute,
        "goal_id": goal_id,
        "global_registry": str(global_path),
        "source_registry": str(source_registry_path),
        "existing_agents": existing_agents,
        "requested_agents": requested_agents,
        "registered_agents": existing_agents,
        "changed": False,
        "written": False,
        "error_kind": "agent_identity_already_registered",
        "error": (
            "fresh agent registration requires an unused agent id; already "
            f"registered: {', '.join(collisions)}"
        ),
        "recommended_action": (
            "choose a different public-safe agent id and rerun the preview; continue "
            "only after the execute result reports ok=true, changed=true, and written=true"
        ),
    }


_AGENT_REGISTRATION_CONTINUATION = (
    "continue when the execute result reports ok=true and every requested id "
    "appears in registered_agents; an already-registered id is an idempotent "
    "success with changed=false and written=false, while a newly added id also "
    "requires changed=true, written=true and registration_readback.verified=true"
)


def _empty_agent_request_payload(
    *,
    execute: bool,
    goal_id: str,
    global_path: Path,
    source_registry_path: Path,
    existing_agents: list[str],
) -> dict[str, object]:
    return {
        "ok": False,
        "dry_run": not execute,
        "execute": execute,
        "goal_id": goal_id,
        "global_registry": str(global_path),
        "source_registry": str(source_registry_path),
        "existing_agents": existing_agents,
        "requested_agents": [],
        "rejected_agents": [],
        "registered_agents": existing_agents,
        "changed": False,
        "written": False,
        "error_kind": "agent_identity_empty",
        "error": (
            "register-agent requires at least one agent id; --agent-id contained "
            "only empty or delimiter-only values"
        ),
        "recommended_action": (
            "rerun with at least one lowercase public-safe agent id per token "
            "(letters, digits, dot, underscore, colon, at-sign or hyphen); use "
            "configure-goal --registered-agent to replace or clear an existing roster; "
            "drop --require-new when the corrected id is already registered; "
            f"{_AGENT_REGISTRATION_CONTINUATION}"
        ),
    }


def _rejected_agent_preview(value: str, limit: int = 80) -> str:
    """Keep one rejected token readable on one CLI line."""
    return value[:limit].replace("\r", "\\r").replace("\n", "\\n")


def _invalid_agent_identity_payload(
    *,
    execute: bool,
    goal_id: str,
    global_path: Path,
    source_registry_path: Path,
    existing_agents: list[str],
    requested_agents: list[str],
    rejected_agents: list[str],
) -> dict[str, object]:
    previews = ", ".join(repr(_rejected_agent_preview(value)) for value in rejected_agents)
    return {
        "ok": False,
        "dry_run": not execute,
        "execute": execute,
        "goal_id": goal_id,
        "global_registry": str(global_path),
        "source_registry": str(source_registry_path),
        "existing_agents": existing_agents,
        "requested_agents": requested_agents,
        "rejected_agents": rejected_agents,
        "registered_agents": existing_agents,
        "changed": False,
        "written": False,
        "error_kind": "agent_identity_invalid",
        "error": (
            "registered agents must be public-safe tokens such as "
            f"codex-main-control; rejected: {previews}"
        ),
        "recommended_action": (
            "rerun with one lowercase public-safe agent id per token (letters, "
            "digits, dot, underscore, colon, at-sign or hyphen) and inspect "
            "rejected_agents; drop --require-new when the corrected id is already "
            f"registered; {_AGENT_REGISTRATION_CONTINUATION}"
        ),
    }


def _agent_registration_readback(
    *,
    source_registry_path: Path,
    global_path: Path | None,
    goal_id: str,
    requested_agents: list[str],
) -> dict[str, object]:
    source_agents = _goal_registered_agents(_registry_goal(source_registry_path, goal_id))
    global_agents = (
        _goal_registered_agents(_registry_goal(global_path, goal_id))
        if global_path is not None else None
    )
    requested_present = all(agent_id in source_agents for agent_id in requested_agents)
    return {
        "schema_version": "loopx_agent_registration_readback_v0",
        "performed": True,
        "verified": requested_present and (global_agents is None or source_agents == global_agents),
        "requested_agents": requested_agents,
        "source_registered_agents": source_agents,
        "global_registered_agents": global_agents,
    }


def _goal_is_synced_projection(goal: Mapping[str, object] | None) -> bool:
    if not isinstance(goal, Mapping):
        return False
    return "synced_at" in goal or "authority_source_count" in goal


def _repo_project_registry_has_goal(
    goal: Mapping[str, object] | None,
    *,
    goal_id: str,
    invoked_registry_path: Path,
) -> bool:
    if not isinstance(goal, Mapping):
        return False
    raw_repo = str(goal.get("repo") or "").strip()
    if not raw_repo:
        return False
    project_registry = (Path(raw_repo).expanduser() / ".loopx" / "registry.json").resolve()
    if project_registry == invoked_registry_path.expanduser().resolve() or not project_registry.exists():
        return False
    try:
        payload = load_registry(project_registry)
    except (OSError, ValueError, json.JSONDecodeError):
        return True
    return any(str(item.get("id") or "") == goal_id for item in registry_goals(payload))


def register_agent_via_source_registry(
    *,
    runtime_root_arg: str | None,
    goal_id: str,
    agent_ids: list[str],
    execute: bool,
    require_new: bool = False,
    require_active: bool = False,
    registry_path_arg: Path | None = None,
) -> dict[str, object]:
    global_path = explicit_global_registry(runtime_root_arg, registry_path=registry_path_arg)
    if registry_path_arg is None and not global_path.exists():
        raise FileNotFoundError(f"global registry does not exist: {global_path}")
    # A bound runtime supplies missing defaults. Passing a diagnostic override
    # here would treat the projection as the source and bypass its project link.
    route = resolve_goal_source_runtime_route(
        registry_path=registry_path_arg or global_path,
        goal_id=goal_id,
        undeclared_runtime_root=global_path.parent,
    )
    invoked_path = Path(str(route["invoked_registry"])).expanduser().resolve()
    candidate_source_path = Path(str(route["source_registry"])).expanduser().resolve()
    global_resolved = global_path.expanduser().resolve()
    route_status = str(route["status"])
    needs_global_ownership_probe = (
        route_status == "global_runtime"
        or candidate_source_path == invoked_path
        or candidate_source_path == global_resolved
    )
    inspected_global_path = invoked_path if route_status == "global_runtime" else global_resolved
    inspected_goal = (
        _registry_goal(inspected_global_path, goal_id)
        if needs_global_ownership_probe and inspected_global_path.exists()
        else None
    )
    route_decision = effect_runtime_result(
        "goal.agent_registration.route.decide",
        {
            "goal_id": goal_id,
            "route_status": route_status,
            "invoked_registry_path": str(invoked_path),
            "source_registry_path": str(candidate_source_path),
            "global_registry_path": str(global_resolved),
            "canonical_invoked_global_registry_path": str(
                global_registry_path(invoked_path.parent).expanduser().resolve()
            ),
            "canonical_global_registry_path": str(
                global_registry_path(global_resolved.parent).expanduser().resolve()
            ),
            "invoked_registry_exists": invoked_path.exists(),
            "global_registry_exists": global_resolved.exists(),
            "global_goal_is_projection": _goal_is_synced_projection(inspected_goal),
            "repo_project_registry_has_goal": _repo_project_registry_has_goal(
                inspected_goal,
                goal_id=goal_id,
                invoked_registry_path=inspected_global_path,
            ),
        },
    )
    if route_decision.get("kind") != "route":
        raise ValueError(
            str(
                route_decision.get("error")
                or f"{goal_id}: unable to resolve agent registration registry"
            )
        )
    source_registry_path = Path(str(route_decision["target_registry"]))
    global_path = Path(str(route_decision["global_registry"]))
    sync_global = bool(route_decision.get("sync_to_global"))
    direct_global_owner = source_registry_path.resolve() == global_path.resolve()
    source_goal = _registry_goal(source_registry_path, goal_id)
    existing_agents = _goal_registered_agents(source_goal)
    requested_agents, rejected_agents = agent_registration_tokens(agent_ids)
    if not requested_agents and not rejected_agents:
        # An empty parsed request would otherwise configure the Goal with an empty
        # roster (and peer_v1) and report written=true from no usable input.
        return _empty_agent_request_payload(
            execute=execute,
            goal_id=goal_id,
            global_path=global_path,
            source_registry_path=source_registry_path,
            existing_agents=existing_agents,
        )
    if rejected_agents:
        return _invalid_agent_identity_payload(
            execute=execute,
            goal_id=goal_id,
            global_path=global_path,
            source_registry_path=source_registry_path,
            existing_agents=existing_agents,
            requested_agents=requested_agents,
            rejected_agents=rejected_agents,
        )
    collisions = [agent_id for agent_id in requested_agents if agent_id in existing_agents]
    if require_new and collisions:
        return _fresh_agent_collision_payload(
            execute=execute,
            goal_id=goal_id,
            global_path=global_path,
            source_registry_path=source_registry_path,
            existing_agents=existing_agents,
            requested_agents=requested_agents,
            collisions=collisions,
        )
    merged_agents = list(existing_agents)
    for agent_id in requested_agents:
        if agent_id not in merged_agents:
            merged_agents.append(agent_id)
    global_writability: dict[str, object] | None = None
    if execute and sync_global:
        global_writability = probe_registry_write_path(global_path, create_parent=True)
        if not global_writability.get("ok"):
            return {
                "ok": False,
                "dry_run": False,
                "execute": True,
                "goal_id": goal_id,
                "global_registry": str(global_path),
                "source_registry": str(source_registry_path),
                "existing_agents": existing_agents,
                "requested_agents": requested_agents,
                "registered_agents": merged_agents,
                "changed": merged_agents != existing_agents,
                "written": False,
                "host_loop_activation": unresolved_host_loop_activation(),
                "global_registry_writability": global_writability,
                "global_sync": {
                    "ok": False,
                    "enabled": True,
                    "wrote": False,
                    "write_denied": True,
                    "error_kind": "global_registry_write_denied",
                    "global_registry": str(global_path),
                    "global_registry_writability": global_writability,
                    "recommended_action": global_writability.get("recommended_action"),
                },
                "error": str(global_writability.get("error") or "global registry is not writable"),
                "recommended_action": global_writability.get("recommended_action"),
            }
    sync_payload: dict[str, object] | None = None
    readback_payload: dict[str, object] = {
        "schema_version": "loopx_agent_registration_readback_v0",
        "performed": False,
        "verified": False,
    }
    if execute:
        with project_registry_transaction(
            source_registry_path,
            agent_id=requested_agents[0] if len(requested_agents) == 1 else None,
            operation="register_agent",
        ) as registry_transaction:
            source_goal = next(
                (
                    item
                    for item in registry_goals(registry_transaction.payload_copy())
                    if item.get("id") == goal_id
                ),
                None,
            )
            if source_goal is None:
                raise ValueError(
                    f"{goal_id}: registry does not contain the goal: "
                    f"{source_registry_path}"
                )
            if direct_global_owner:
                locked_source = str(source_goal.get("source_registry") or "").strip()
                if (
                    (
                        locked_source
                        and Path(locked_source).expanduser().resolve()
                        != global_path.resolve()
                    )
                    or _goal_is_synced_projection(source_goal)
                    or _repo_project_registry_has_goal(
                        source_goal,
                        goal_id=goal_id,
                        invoked_registry_path=global_path,
                    )
                ):
                    raise ValueError(
                        f"{goal_id}: global registry entry has no source_registry; "
                        "use configure-goal with an explicit --registry instead of connect"
                    )
            existing_agents = _goal_registered_agents(source_goal)
            # Interactive enrollment must still be allowed at the source write,
            # even when a global projection or an open form predates a stop.
            if require_active and goal_is_stopped(source_goal):
                return {
                    "ok": False,
                    "error_kind": "goal_stopped",
                    "error": "Resume this Goal before adding a member.",
                    "goal_id": goal_id,
                    "registered_agents": existing_agents,
                    "changed": False,
                    "written": False,
                }
            collisions = [
                agent_id for agent_id in requested_agents if agent_id in existing_agents
            ]
            if require_new and collisions:
                return _fresh_agent_collision_payload(
                    execute=True,
                    goal_id=goal_id,
                    global_path=global_path,
                    source_registry_path=source_registry_path,
                    existing_agents=existing_agents,
                    requested_agents=requested_agents,
                    collisions=collisions,
                )
            merged_agents = list(existing_agents)
            for agent_id in requested_agents:
                if agent_id not in merged_agents:
                    merged_agents.append(agent_id)
            configure_payload = configure_goal(
                registry_path=source_registry_path,
                goal_id=goal_id,
                registered_agents=merged_agents,
                agent_model="peer_v1",
                execute=True,
                _registry_transaction=registry_transaction,
            )
            if configure_payload.get("written"):
                if sync_global:
                    sync_payload = sync_project_registry_to_global(
                        registry_path=source_registry_path,
                        # Sync back to the same shared registry that supplied source_registry.
                        # A project-local common_runtime_root must not redirect this write.
                        runtime_root_override=str(global_path.parent),
                        goal_id=goal_id,
                        dry_run=False,
                    )
                readback_payload = _agent_registration_readback(
                    source_registry_path=source_registry_path,
                    global_path=global_path if (sync_global or direct_global_owner) else None,
                    goal_id=goal_id,
                    requested_agents=requested_agents,
                )
    else:
        configure_payload = configure_goal(
            registry_path=source_registry_path,
            goal_id=goal_id,
            registered_agents=merged_agents,
            agent_model="peer_v1",
            execute=False,
        )
    sync_ok = bool(sync_payload.get("ok", True)) if isinstance(sync_payload, dict) else True
    readback_ok = (
        bool(readback_payload.get("verified"))
        if execute and configure_payload.get("written")
        else True
    )
    overall_ok = sync_ok and readback_ok
    result = {
        "ok": overall_ok,
        "dry_run": not execute,
        "execute": execute,
        "goal_id": goal_id,
        "global_registry": str(global_path),
        "source_registry": str(source_registry_path),
        "existing_agents": existing_agents,
        "requested_agents": requested_agents,
        "registered_agents": merged_agents,
        "changed": configure_payload.get("changed"),
        "written": configure_payload.get("written"),
        "configure_goal": configure_payload,
        "global_registry_writability": global_writability or {},
        "partial_write": bool(execute and configure_payload.get("written") and not overall_ok),
        "recommended_action": (
            sync_payload.get("recommended_action")
            if isinstance(sync_payload, dict) and sync_payload.get("ok") is False
            else (
                "repair the source/global registration readback mismatch before continuation"
                if not readback_ok
                else None
            )
        ),
        "global_sync": sync_payload or {"enabled": execute and sync_global, "wrote": False},
        "registration_readback": readback_payload,
    }
    result["host_loop_activation"] = unresolved_host_loop_activation()
    return result


def unresolved_host_loop_activation() -> dict[str, object]:
    return {
        "schema_version": "loopx_host_loop_activation_v0",
        "host_surface": "unresolved",
        "status": "selection_required",
        "activated": False,
        "recommended_action": (
            "run `loopx agent-onboard --list-agent-types`, then rerun onboarding "
            "with the exact agent type; do not claim setup complete until the "
            "host-specific activation is proven or a concrete host-tool gate is reported"
        ),
    }


def register_registry_admin_commands(subparsers: argparse._SubParsersAction) -> None:
    register_configure_goal_command(subparsers)
    register_goal_lifecycle_command(subparsers)
    register_goal_actions_command(subparsers)

    register_agent_parser = subparsers.add_parser(
        "register-agent",
        help="Register an automation agent through the existing global source_registry without reconnecting the goal.",
    )
    register_agent_parser.add_argument("--goal-id", required=True, help="Goal id already present in the global registry.")
    register_agent_parser.add_argument(
        "--agent-id",
        action="append",
        required=True,
        help="Public-safe agent id to add. Repeatable; comma-separated values are also accepted.",
    )
    register_agent_parser.add_argument(
        "--require-new",
        action="store_true",
        help=(
            "Fail when any requested id is already registered. Fresh-agent onboarding "
            "uses this to prevent accidental takeover; ordinary registration remains "
            "idempotent without the flag."
        ),
    )
    register_agent_parser.add_argument(
        "--execute",
        action="store_true",
        help="Write the source registry and sync it globally. Without this flag, preview only.",
    )

    register_registry_thread_resolution_command(subparsers)

    bind_thread_parser = subparsers.add_parser(
        "bind-agent-thread",
        help="Bind a stable host thread to one already registered LoopX agent.",
    )
    bind_thread_parser.add_argument("--goal-id", required=True, help="Goal id already present in the global registry.")
    bind_thread_parser.add_argument("--thread-id", required=True, help="Stable opaque host thread id.")
    bind_thread_parser.add_argument("--host-surface", required=True, help="Host surface such as codex-app.")
    bind_thread_parser.add_argument("--agent-id", required=True, help="Already registered public-safe agent id.")
    bind_thread_parser.add_argument("--execute", action="store_true", help="Write the binding; otherwise preview only.")
    bind_thread_parser.add_argument(
        "--with-agy-hooks",
        action="store_true",
        help="Also preview or atomically write the bound Antigravity Stop recovery hook in hooks.json.",
    )
    bind_thread_parser.add_argument(
        "--agy-home",
        help="Antigravity config home for --with-agy-hooks (defaults to AGY_HOME or ~/.gemini/config).",
    )
    bind_thread_parser.add_argument(
        "--cli-bin",
        help="LoopX CLI executable path/name recorded in hooks.json and launchd plist when using --with-agy-hooks or --with-agy-watchdog.",
    )
    bind_thread_parser.add_argument(
        "--with-agy-watchdog",
        action="store_true",
        help="Also preview or install/load the per-session macOS LaunchAgent watchdog (`install-launchd`).",
    )
    bind_thread_parser.add_argument(
        "--launch-agents-dir",
        help="Override ~/Library/LaunchAgents when using --with-agy-watchdog.",
    )
    bind_thread_parser.add_argument(
        "--watchdog-state-dir",
        help="Override ~/.loopx/host-state/antigravity when using --with-agy-watchdog.",
    )
    bind_thread_parser.add_argument(
        "--watchdog-interval-seconds",
        type=int,
        help="Override LaunchAgent StartInterval seconds when using --with-agy-watchdog.",
    )
    bind_thread_parser.add_argument(
        "--watchdog-long-idle-seconds",
        type=int,
        help="Override long-idle wake threshold seconds when using --with-agy-watchdog.",
    )
    bind_thread_parser.add_argument(
        "--watchdog-cooldown-seconds",
        type=int,
        help="Override minimum stall-wake cooldown seconds when using --with-agy-watchdog.",
    )
    bind_thread_parser.add_argument(
        "--no-load",
        action="store_true",
        help="Write or remove the LaunchAgent plist without invoking launchctl when using --with-agy-watchdog.",
    )

    unbind_thread_parser = subparsers.add_parser(
        "unbind-agent-thread",
        help="Remove one exact host-thread binding from its expected LoopX agent.",
    )
    unbind_thread_parser.add_argument("--goal-id", required=True, help="Goal id already present in the global registry.")
    unbind_thread_parser.add_argument("--thread-id", required=True, help="Stable opaque host thread id.")
    unbind_thread_parser.add_argument("--host-surface", required=True, help="Host surface such as codex-app.")
    unbind_thread_parser.add_argument("--agent-id", required=True, help="Expected registered public-safe agent id.")
    unbind_thread_parser.add_argument("--execute", action="store_true", help="Remove the binding; otherwise preview only.")
    unbind_thread_parser.add_argument(
        "--with-agy-hooks",
        action="store_true",
        help="Also preview or retire only this thread's Antigravity Stop recovery hook from hooks.json.",
    )
    unbind_thread_parser.add_argument(
        "--agy-home",
        help="Antigravity config home for --with-agy-hooks (defaults to AGY_HOME or ~/.gemini/config).",
    )
    unbind_thread_parser.add_argument(
        "--cli-bin",
        help="LoopX CLI executable path/name passed to Antigravity hook/watchdog teardown.",
    )
    unbind_thread_parser.add_argument(
        "--with-agy-watchdog",
        action="store_true",
        help="Also preview or uninstall/unload this session's macOS LaunchAgent watchdog.",
    )
    unbind_thread_parser.add_argument(
        "--launch-agents-dir",
        help="Override ~/Library/LaunchAgents when using --with-agy-watchdog.",
    )
    unbind_thread_parser.add_argument(
        "--watchdog-state-dir",
        help="Override ~/.loopx/host-state/antigravity when using --with-agy-watchdog.",
    )
    unbind_thread_parser.add_argument(
        "--no-load",
        action="store_true",
        help="Remove the LaunchAgent plist without invoking launchctl when using --with-agy-watchdog.",
    )

    register_registry_lifecycle_commands(subparsers)
    register_registry_authority_commands(subparsers)


class _BindingRouteError(ValueError):
    def __init__(self, error_kind: str, message: str) -> None:
        super().__init__(message)
        self.error_kind = error_kind


def _registry_goal_fact(path: Path, goal_id: str) -> tuple[bool, dict[str, object] | None, bool]:
    if not path.exists():
        return False, None, False
    payload = load_registry(path)
    goal = next((item for item in registry_goals(payload) if item.get("id") == goal_id), None)
    return True, goal, bool(payload.get("common_runtime_root"))


def _resolve_thread_binding_target(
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
        raise _BindingRouteError(
            str(decision.get("error_kind") or "bind_failed"),
            str(decision.get("error") or f"{args.goal_id}: unable to resolve thread binding registry"),
        )
    return (
        Path(str(decision["target_registry"])),
        global_path,
        bool(decision.get("sync_to_global")),
    )


def handle_registry_admin_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    print_payload: PrintPayload,
    registry_was_supplied: bool = False,
) -> int | None:
    if args.command not in REGISTRY_ADMIN_COMMANDS:
        return None

    if args.command == "goal-lifecycle":
        return handle_goal_lifecycle_command(
            args,
            registry_path=registry_path,
            print_payload=print_payload,
        )

    if args.command == "goal-actions":
        return handle_goal_actions_command(
            args,
            registry_path=registry_path,
            print_payload=print_payload,
        )

    if args.command == "configure-goal":
        try:
            agent_work_modes: dict[str, str] = {}
            for raw_work_mode in args.agent_work_modes or []:
                agent_id, separator, mode = str(raw_work_mode).partition("=")
                if not separator or not agent_id.strip() or not mode.strip():
                    raise ValueError(
                        "--agent-work-mode must use AGENT_ID=active|monitor_only"
                    )
                if agent_id.strip() in agent_work_modes:
                    raise ValueError(
                        f"duplicate --agent-work-mode for {agent_id.strip()}"
                    )
                agent_work_modes[agent_id.strip()] = mode.strip()
            agent_profiles = [
                json.loads(raw_profile)
                for raw_profile in (args.agent_profile_jsons or [])
            ]
            todo_lifecycle_authority = [
                json.loads(raw_grant)
                for raw_grant in (args.todo_lifecycle_authority_jsons or [])
            ]
            payload = configure_goal_with_global_sync(
                registry_path=registry_path,
                goal_id=args.goal_id,
                runtime_root_override=args.runtime_root,
                quota_compute=args.quota_compute,
                quota_window_hours=args.quota_window_hours,
                execution_turn_granularity=args.execution_turn_granularity,
                execution_replan_after_todos=args.execution_replan_after_todos,
                execution_replan_after_turns=args.execution_replan_after_turns,
                execution_planning_horizon_goal=args.execution_planning_horizon_goal,
                clear_execution_planning_horizon_goal=args.clear_execution_planning_horizon_goal,
                execution_yardstick_enabled=args.execution_yardstick_enabled,
                clear_execution_yardstick_enabled=args.clear_execution_yardstick_enabled,
                clear_execution_replan_after_turns=args.clear_execution_replan_after_turns,
                clear_execution_replan_after_todos=bool(
                    args.clear_execution_replan_after_todos
                ),
                self_repair_enabled=args.self_repair_enabled,
                self_repair_health=args.self_repair_health,
                self_repair_waiting_projection=args.self_repair_waiting_projection,
                pull_request_review_configuration=({
                    **({"wait_for_ci": args.pr_review_wait_for_ci} if args.pr_review_wait_for_ci is not None else {}),
                    **({"anti_entropy_review": args.pr_review_anti_entropy_review} if getattr(args, "pr_review_anti_entropy_review", None) is not None else {}),
                    **({"review_order": getattr(args, "pr_review_order", None)} if getattr(args, "pr_review_order", None) is not None else {}),
                    **({"owner_logins": getattr(args, "pr_review_owner_login", None)} if getattr(args, "pr_review_owner_login", None) is not None else
                       {"owner_logins": []} if getattr(args, "clear_pr_review_owner_logins", False) else {}),
                    **({"repositories": getattr(args, "pr_review_repo", None)} if getattr(args, "pr_review_repo", None) is not None else
                       {"repositories": []} if getattr(args, "clear_pr_review_repos", False) else {}),
                } or None),
                pull_request_review_agent_orders=(dict(_pr_review_agent_order_pair(value) for value in getattr(args, "pr_review_agent_order", [])) or None),
                clear_pull_request_review_configuration=args.clear_pr_review_configuration,
                change_quality_enabled=args.change_quality_enabled,
                change_quality_safe_fix=args.change_quality_safe_fix,
                change_quality_strict_receipt=args.change_quality_strict_receipt,
                clear_change_quality_configuration=bool(
                    args.clear_change_quality_configuration
                ),
                progress_review_mode=args.progress_review_mode,
                progress_review_signal=args.progress_review_signal,
                progress_review_drift_threshold=args.progress_review_drift_threshold,
                progress_review_contract_revision=args.progress_review_contract_revision,
                clear_progress_review_configuration=bool(
                    args.clear_progress_review_configuration
                ),
                multi_subagent_feature=args.multi_subagent_feature,
                capability_improvement_configuration=({
                    key: value for key, value in {
                        "mode": args.capability_improvement_mode,
                        "discovery_budget_minutes": args.capability_discovery_budget_minutes,
                        "max_trials": args.capability_max_trials,
                    }.items() if value is not None
                } or None),
                clear_capability_improvement_configuration=args.clear_capability_improvement_configuration,
                orchestration_mode=args.orchestration_mode,
                spawn_allowed=args.spawn_allowed,
                max_children=args.max_children,
                align_codex_subagent_capacity=bool(
                    args.align_codex_subagent_capacity
                ),
                codex_host_capacity_planner=plan_codex_subagent_capacity,
                codex_host_capacity_applier=apply_codex_subagent_capacity,
                subagent_model=args.subagent_model,
                subagent_reasoning_effort=args.subagent_reasoning_effort,
                clear_subagent_model_config=args.clear_subagent_model_config,
                subagent_execution_config=args.subagent_execution_config,
                clear_subagent_execution_config=bool(
                    args.clear_subagent_execution_config
                ),
                allowed_domains=args.allowed_domain,
                clear_allowed_domains=bool(args.clear_allowed_domains),
                explore_harness_enabled=args.explore_harness_enabled,
                explore_harness_profile=args.explore_harness_profile,
                clear_explore_harness_profile=bool(args.clear_explore_harness_profile),
                explore_composition_mode=args.explore_composition_mode,
                explore_composition_scope_id=args.explore_composition_scope_id,
                explore_graph_enabled=args.explore_graph_enabled,
                explore_mode=args.explore_mode,
                clear_explore_configuration=bool(args.clear_explore_configuration),
                lark_kanban_heartbeat_sync=args.lark_kanban_heartbeat_sync,
                registered_agents=args.registered_agents,
                clear_registered_agents=bool(args.clear_registered_agents),
                peer_task_coordinator=args.peer_task_coordinator,
                clear_peer_task_coordinator=bool(
                    args.clear_peer_task_coordinator
                ),
                agent_profiles=agent_profiles,
                agent_preferences_json=args.agent_preferences_json,
                expected_preference_revision=args.expected_preference_revision,
                clear_agent_profiles=args.clear_agent_profiles,
                agent_work_modes=agent_work_modes or None,
                clear_agent_work_modes=args.clear_agent_work_modes,
                todo_lifecycle_authority=todo_lifecycle_authority,
                clear_todo_lifecycle_authority=(
                    args.clear_todo_lifecycle_authority
                ),
                agent_model=args.agent_model,
                automation_prompt_migration_ack=args.ack_automation_prompt_migration,
                supervisor_agent=args.supervisor_agent,
                supervised_agents=args.supervised_agents,
                clear_supervisor=bool(args.clear_supervisor),
                write_scope=args.write_scope,
                replace_write_scope=bool(args.replace_write_scope),
                clear_write_scope=bool(args.clear_write_scope),
                local_authority_shadow_file=bool(
                    args.local_authority_shadow_file
                ),
                clear_local_authority_shadow=bool(
                    args.clear_local_authority_shadow
                ),
                coordination_runtime_shadow_file=bool(
                    args.coordination_runtime_shadow_file
                ),
                clear_coordination_runtime_shadow=bool(
                    args.clear_coordination_runtime_shadow
                ),
                waiting_on=args.waiting_on,
                clear_waiting_on=bool(args.clear_waiting_on),
                boundary_authority_scopes=args.boundary_authority_scope,
                boundary_authority_source=args.boundary_authority_source,
                boundary_authority_decision_id=args.boundary_authority_decision_id,
                boundary_authority_recorded_at=args.boundary_authority_recorded_at,
                boundary_authority_expires_at=args.boundary_authority_expires_at,
                clear_boundary_authority=bool(args.clear_boundary_authority),
                issue_fix_reviewer_notification_config=(
                    args.issue_fix_reviewer_notification_config
                ),
                clear_issue_fix_reviewer_notification_config=bool(
                    args.clear_issue_fix_reviewer_notification_config
                ),
                lark_event_inbox_config=args.lark_event_inbox_config,
                lark_event_inbox_agent_id=args.lark_event_inbox_agent_id,
                clear_lark_event_inbox_config=bool(
                    args.clear_lark_event_inbox_config
                ),
                reward_memory_config=args.reward_memory_config,
                reward_memory_agents=args.reward_memory_agents,
                reward_memory_agent_id=args.reward_memory_agent_id,
                clear_reward_memory_config=bool(
                    args.clear_reward_memory_config
                ),
                execute=bool(args.execute),
            )
            if payload.get("ok") and "agent_preference_plan" not in payload:
                payload["host_loop_activation"] = unresolved_host_loop_activation()
        except Exception as exc:
            payload = {
                "ok": False,
                "dry_run": not bool(args.execute),
                "execute": bool(args.execute),
                "registry": str(registry_path),
                "goal_id": args.goal_id,
                "changed": False,
                "written": False,
                "error": str(exc),
            }
        print_payload(payload, args.format, render_configure_goal_markdown)
        return 0 if payload.get("ok") else 1

    if args.command == "register-agent":
        try:
            payload = register_agent_via_source_registry(
                runtime_root_arg=args.runtime_root,
                goal_id=args.goal_id,
                agent_ids=args.agent_id,
                execute=bool(args.execute),
                require_new=bool(args.require_new),
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "dry_run": not bool(args.execute),
                "execute": bool(args.execute),
                "goal_id": args.goal_id,
                "changed": False,
                "written": False,
                "error": str(exc),
                **lock_timeout_error_fields(exc),
            }
        print_payload(payload, args.format, render_register_agent_markdown)
        return 0 if payload.get("ok") else 1

    thread_resolution_result = handle_registry_thread_resolution_command(
        args,
        registry_path=registry_path,
        print_payload=print_payload,
    )
    if thread_resolution_result is not None:
        return thread_resolution_result

    if args.command in {"bind-agent-thread", "unbind-agent-thread"}:
        try:
            with_agy_hooks = bool(getattr(args, "with_agy_hooks", False))
            with_agy_watchdog = bool(getattr(args, "with_agy_watchdog", False))
            if with_agy_hooks and args.host_surface not in {"agy", "antigravity-app"}:
                raise ValueError(
                    "--with-agy-hooks requires --host-surface agy or antigravity-app"
                )
            if with_agy_watchdog and args.host_surface not in {"agy", "antigravity-app"}:
                raise ValueError(
                    "--with-agy-watchdog requires --host-surface agy or antigravity-app"
                )
            source_path, global_path, sync_to_global = _resolve_thread_binding_target(
                args=args,
                registry_path=registry_path,
                registry_was_supplied=registry_was_supplied,
            )
            if args.execute:
                write_target = global_path if sync_to_global else source_path
                writability = probe_registry_write_path(
                    write_target, create_parent=sync_to_global
                )
                if not writability.get("ok"):
                    denied_kind = (
                        "global_registry_write_denied"
                        if sync_to_global or source_path == global_path.expanduser().resolve()
                        else "registry_write_denied"
                    )
                    payload = {
                        "ok": False,
                        "dry_run": False,
                        "execute": True,
                        "goal_id": args.goal_id,
                        "changed": False,
                        "written": False,
                        "error_kind": denied_kind,
                        "global_registry_writability": writability,
                        "recommended_action": writability.get("recommended_action"),
                    }
                    print_payload(payload, args.format, render_register_agent_markdown)
                    return 1
            binding_operation = (
                bind_thread_agent_in_registry
                if args.command == "bind-agent-thread"
                else unbind_thread_agent_in_registry
            )
            payload = binding_operation(
                registry_path=source_path,
                goal_id=args.goal_id,
                host_surface=args.host_surface,
                thread_id=args.thread_id,
                agent_id=args.agent_id,
                execute=bool(args.execute),
            )
            payload["global_registry"] = str(global_path)
            payload["source_registry"] = str(source_path)
            if args.execute and payload.get("ok"):
                if sync_to_global:
                    payload["global_sync"] = sync_project_registry_to_global(
                        registry_path=source_path,
                        runtime_root_override=str(global_path.parent),
                        goal_id=args.goal_id,
                        dry_run=False,
                    )
                    readback_targets = (source_path, global_path)
                else:
                    payload["global_sync"] = {
                        "enabled": False,
                        "ok": True,
                        "wrote": False,
                    }
                    readback_targets = (source_path,)
                bindings_readback = [
                    resolve_thread_agent_binding(
                        _registry_goal(target, args.goal_id),
                        host_surface=args.host_surface,
                        thread_id=args.thread_id,
                        exact_surface=True,
                    )
                    for target in readback_targets
                ]
                if args.command == "bind-agent-thread":
                    readback_verified = all(
                        binding.get("status") == "bound"
                        and binding.get("agent_id") == args.agent_id
                        for binding in bindings_readback
                    )
                else:
                    readback_verified = all(
                        binding.get("status") == "missing"
                        for binding in bindings_readback
                    ) and all(
                        args.agent_id in _goal_registered_agents(_registry_goal(target, args.goal_id))
                        for target in readback_targets
                    )
                payload["registration_readback"] = {"verified": readback_verified}
                payload["ok"] = bool(payload["global_sync"].get("ok")) and readback_verified
                if not payload["ok"]:
                    payload["error_kind"] = "thread_agent_binding_readback_failed"
            else:
                payload["global_sync"] = {"enabled": bool(args.execute and sync_to_global), "wrote": False}
            if with_agy_hooks or with_agy_watchdog:
                from ..hosts.agy.hooks_sync import sync_antigravity_thread_binding

                sync_antigravity_thread_binding(
                    args=args,
                    payload=payload,
                    source_path=source_path,
                    runtime_root=str(global_path.parent),
                    with_hooks=with_agy_hooks,
                    with_watchdog=with_agy_watchdog,
                    uninstall=(args.command == "unbind-agent-thread"),
                )
        except Exception as exc:
            payload = {
                "ok": False,
                "dry_run": not bool(args.execute),
                "execute": bool(args.execute),
                "goal_id": args.goal_id,
                "changed": False,
                "written": False,
                "error": str(exc),
                **lock_timeout_error_fields(exc),
            }
            if isinstance(exc, (AgentNotRegisteredError, _BindingRouteError)):
                payload["error_kind"] = exc.error_kind
        print_payload(payload, args.format, render_register_agent_markdown)
        return 0 if payload.get("ok") else 1

    lifecycle_result = handle_registry_lifecycle_command(
        args,
        registry_path=registry_path,
        print_payload=print_payload,
    )
    if lifecycle_result is not None:
        return lifecycle_result

    return handle_registry_authority_command(
        args,
        registry_path=registry_path,
        print_payload=print_payload,
    )

"""Keep a rejected write or maintenance refresh attached to its owed Turn.

The shared TS closeout reader selects persisted debt; this adapter only exposes
its exact readback and CLI continuation. It never admits or settles a Turn.
"""
from __future__ import annotations

import argparse
import importlib
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..control_plane.effect_program import SettlementIdentity

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "registered_agent_ids_for_goal": ("..agent_registry", "registered_agent_ids_for_goal"),
    "qualify_delivery_workspace_isolation": (
        "..control_plane.agents.delivery_workspace",
        "qualify_delivery_workspace_isolation",
    ),
    "capture_delivery_workspace": ("..control_plane.agents.workspace_guard", "capture_delivery_workspace"),
    "read_canonical_todos_if_promoted": (
        "..control_plane.coordination.local_authority",
        "read_canonical_todos_if_promoted",
    ),
    "SettlementIdentity": ("..control_plane.effect_program", "SettlementIdentity"),
    "resolve_goal_state": ("..control_plane.goals.state_resolution", "resolve_goal_state"),
    "attach_settlement_progress": ("..control_plane.quota.settlement", "attach_settlement_progress"),
    "read_heartbeat_settlement": ("..control_plane.quota.settlement", "read_heartbeat_settlement"),
    "receipt_bound_execution_preparation": (
        "..control_plane.quota.settlement",
        "receipt_bound_execution_preparation",
    ),
    "resolve_settlement_workspace_requirement": (
        "..control_plane.quota.settlement_workspace_causality",
        "resolve_settlement_workspace_requirement",
    ),
    "uses_registered_verification_workspace": (
        "..control_plane.quota.settlement_workspace_causality",
        "uses_registered_verification_workspace",
    ),
    "normalize_todo_task_repository": ("..control_plane.todos.contract", "normalize_todo_task_repository"),
    "loopx_cli_argv": ("..command_invocation", "loopx_cli_argv"),
    "render_host_cli_command": ("..install_contract", "render_host_cli_command"),
    "load_registry": ("..history", "load_registry"),
    "resolve_runtime_root": ("..paths", "resolve_runtime_root"),
}


def _resolve(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


def _resolve_command_path(path: Path, *, strict: bool = False) -> Path:
    expanded = path.expanduser()
    if strict:
        return expanded.resolve(strict=True)
    return expanded if expanded.is_absolute() else expanded.resolve()


def _verified_recovery_delivery_workspace(
    workspace: str | None,
    *,
    registry: Mapping[str, Any],
    runtime_root: Path,
    args: argparse.Namespace,
    identity: SettlementIdentity,
    workspace_causality: Mapping[str, str] | None,
) -> str | None:
    """Return an absolute workspace path only when it satisfies Todo isolation."""
    if not workspace:
        return None
    with suppress(OSError, RuntimeError, ValueError):
        path = Path(workspace).expanduser().resolve(strict=True)
        if not path.is_dir():
            return None
        registry_goal, resolved_project, _ = _resolve("resolve_goal_state")(
            registry=dict(registry),
            goal_id=identity.goal_id,
            project_override=(
                Path(args.project).expanduser()
                if getattr(args, "project", None)
                else None
            ),
            state_file_override=(
                Path(args.state_file).expanduser()
                if getattr(args, "state_file", None)
                else None
            ),
        )
        task_repository: str | None = None
        if identity.todo_id:
            canonical = _resolve("read_canonical_todos_if_promoted")(
                runtime_root=runtime_root,
                goal_id=identity.goal_id,
                include_summary=False,
            )
            matched = next(
                (
                    item
                    for item in (canonical.get("todos") or ())
                    if isinstance(item, Mapping)
                    and item.get("todo_id") == identity.todo_id
                ),
                None,
            )
            if matched is None:
                return None
            raw_task_repo = matched.get("task_repository")
            if isinstance(raw_task_repo, str) and raw_task_repo.strip():
                task_repository = _resolve("normalize_todo_task_repository")(raw_task_repo)
        capture_ws = _resolve("capture_delivery_workspace")
        delivery_workspace = capture_ws(
            current_path=path,
            peer_independent_worktree_required=False,
            local_goal_id=(
                identity.goal_id if resolved_project is not None else None
            ),
            local_project_root=resolved_project,
            repository_source="refresh_state.delivery_workspace_path",
        )
        if delivery_workspace is None:
            return None
        raw_policy = (
            registry_goal.get("workspace_guard_policy")
            if isinstance(registry_goal, Mapping)
            else None
        )
        policy = raw_policy if isinstance(raw_policy, Mapping) else {}
        explicit_value = policy.get("peer_independent_worktree_required")
        explicit_req = explicit_value if isinstance(explicit_value, bool) else None
        multi_agent_goal = (
            len(
                {
                    agent
                    for agent in _resolve("registered_agent_ids_for_goal")(registry_goal)
                    if agent
                }
            )
            > 1
        )
        settlement_workspace_requirement = _resolve("resolve_settlement_workspace_requirement")(
            workspace_causality,
            settlement_binding_kind=identity.binding_kind.value,
        )
        registered_verification = _resolve("uses_registered_verification_workspace")(
            settlement_workspace_requirement,
            task_repository=task_repository,
            explicit_peer_worktree_requirement=explicit_value,
        )
        if registered_verification:
            if resolved_project is None:
                return None
            if path != resolved_project.expanduser().resolve():
                registered = capture_ws(
                    current_path=resolved_project,
                    local_goal_id=identity.goal_id,
                    local_project_root=resolved_project,
                )
                if (
                    registered is None
                    or registered["workspace_identity"]
                    != delivery_workspace["workspace_identity"]
                ):
                    return None
        elif task_repository is None and resolved_project is not None:
            registered = capture_ws(
                current_path=resolved_project,
                local_goal_id=identity.goal_id,
                local_project_root=resolved_project,
            )
            if (
                registered is None
                or registered["workspace_identity"]
                != delivery_workspace["workspace_identity"]
            ):
                return None
        qualified, peer_independent_worktree_required = (
            _resolve("qualify_delivery_workspace_isolation")(
                delivery_workspace,
                multi_agent_goal=multi_agent_goal,
                explicit_peer_worktree_requirement=(
                    False if registered_verification else explicit_req
                ),
                task_repository=task_repository,
            )
        )
        if qualified is None:
            return None
        if (
            peer_independent_worktree_required
            and qualified.get("workspace_kind") != "independent_git_worktree"
        ):
            return None
        return str(path)
    return None


def original_turn_guard_command(
    identity: SettlementIdentity, *, registry_path: Path, runtime_root: Path,
    goal_ref: Mapping[str, object] | None, available_capabilities: Sequence[str],
) -> str:
    """Re-enter the verified original binding so the guard reads its current phase."""
    resolved_registry = _resolve_command_path(registry_path)
    resolved_runtime = _resolve_command_path(runtime_root)
    return _resolve("render_host_cli_command")([
        *_resolve("loopx_cli_argv")(), "--registry", str(resolved_registry), "--runtime-root", str(resolved_runtime),
        "--format", "json", "quota", "should-run",
        "--runtime-profile", "generic_cli",
        "--goal-id", identity.goal_id, "--agent-id", identity.agent_id,
        "--turn-instance-id", identity.turn_instance_id,
        *(["--todo-id", identity.todo_id] if identity.todo_id else []),
        *(["--goal-instance-id", str(goal_ref["goal_instance_id"])] if goal_ref is not None else []),
        *[word for capability in available_capabilities for word in ("--available-capability", capability)],
    ])


def attach_refresh_settlement_recovery(
    payload: dict[str, Any], args: argparse.Namespace, registry_path: Path,
    goal_ref: Mapping[str, Any] | None,
) -> None:
    """Expose existing debt without turning a state update into a write receipt."""
    if (args.dry_run or not args.agent_id or isinstance(payload.get("settlement_progress"), dict)
            or "settlement_recovery" in payload or "settlement_recovery_error" in payload):
        return
    try:
        resolved_registry = _resolve_command_path(registry_path, strict=True)
        registry = _resolve("load_registry")(resolved_registry)
        runtime_root = _resolve("resolve_runtime_root")(
            registry, args.runtime_root, registry_path=resolved_registry,
        ).expanduser().resolve()
        # TS selects persisted debt and validates every caller-supplied binding
        # against one immutable snapshot; Python supplies no latest-Run guess.
        readback = _resolve("read_heartbeat_settlement")(runtime_root, goal_id=args.goal_id,
            agent_id=args.agent_id, todo_id=args.todo_id,
            replan_obligation_id=args.replan_obligation_id, turn_instance_id=args.turn_instance_id,
            pending_closeout=True, include_record_bodies=False,
            registry_path=resolved_registry, goal_ref=goal_ref)
        if readback is None:
            return
        if readback.identity.failure is not None:
            raise ValueError(readback.identity.failure.reason)
        identity = readback.identity.value
        if identity is None:
            raise RuntimeError("original Turn settlement identity is unavailable")
        recovery: dict[str, Any] = {"ok": True}
        _resolve("attach_settlement_progress")(recovery, readback, registry_path=resolved_registry,
            runtime_root=runtime_root, goal_ref=goal_ref)
        recovery.pop("ok")
        owed = recovery.get("settlement_owed")
        # Use the current complete guard with the original binding. Replan
        # guards recover their obligation from the Turn receipt.
        command = original_turn_guard_command(
            identity, registry_path=resolved_registry, runtime_root=runtime_root, goal_ref=goal_ref,
            available_capabilities=args.available_capabilities or (),
        )
        checkpoint_command = recovery["settlement_progress"].get("checkpoint_context_command")
        recovery.update(required=True, settlement_identity=identity.as_dict(),
            next_cli_actions=[owed["command"] if isinstance(owed, dict) else checkpoint_command or command],
            instruction="This response does not settle the original Turn. Follow its recovery with the same identity; "
                        "state-only updates and installation maintenance cannot replace accountable writeback.")
        if (readback.progress or {}).get("state") == "writeback_required":
            guard_workspace = None
            if (readback.workspace_causality or {}).get("requirement") == "required":
                guard_workspace = _verified_recovery_delivery_workspace(
                    getattr(args, "delivery_workspace_path", None), registry=registry,
                    runtime_root=runtime_root, args=args, identity=identity,
                    workspace_causality=readback.workspace_causality,
                )
                if guard_workspace is not None:
                    recovery["delivery_workspace_path"] = guard_workspace
                    recovery["instruction"] += " Pass delivery_workspace_path as --delivery-workspace-path on writeback."
            if readback.prepared_lease_required or readback.prepared_lease is not None:
                guard_workspace = None
                with suppress(OSError, RuntimeError, ValueError):
                    caller = Path.cwd().resolve(strict=True)
                    if _resolve("receipt_bound_execution_preparation")(
                        readback, runtime_root=runtime_root, workspace_path=caller,
                    ):
                        guard_workspace = str(caller)
                if guard_workspace is None:
                    recovery["instruction"] += " Run the recovery guard from the original task lease's worktree."
            if guard_workspace is not None:
                recovery["recovery_guard_workspace_path"] = guard_workspace
                recovery["instruction"] += " Use recovery_guard_workspace_path for the recovery guard."
        payload["settlement_recovery"] = recovery
    except (OSError, RuntimeError, ValueError) as error:
        # Preserve the original write result, including an already committed
        # state update. An unavailable read is not evidence of no pending debt.
        payload["settlement_recovery_error"] = str(error)

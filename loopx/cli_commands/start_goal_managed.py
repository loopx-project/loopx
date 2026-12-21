"""Compose one checked first task through the existing local execution owners."""

from __future__ import annotations

import argparse
import importlib
from collections.abc import Mapping
import json
import math
import os
from pathlib import Path
import shutil
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..bootstrap import (
        DEFAULT_DOMAIN,
        bootstrap_project,
        initialize_first_goal_storage,
        read_json_if_exists,
    )
    from ..cli_runtime import add_subcommand_format
    from ..control_plane.effect_runtime import _node_executable
    from ..control_plane.goals.source_session_registry_state import canonical_digest
    from ..control_plane.projects.identity import (
        GoalCreationConflictError,
        default_goal_id,
        derive_goal_display_name,
        legacy_derive_goal_display_name,
    )
    from ..control_plane.quota.turn_envelope import COMPLETE_TURN_HOST_REQUEST_SCHEMA
    from ..control_plane.todos.mutation_api import add_goal_todo, update_goal_todo
    from ..control_plane.turn_driver.command_validation import (
        build_loopx_turn_command_validator,
        normalize_host_argv,
    )
    from ..control_plane.turn_driver.executor import inspect_loopx_turn_journal
    from ..control_plane.turn_driver.journal_store import (
        find_loopx_turn_key_by_instance,
        load_loopx_turn_plan_from_journal,
    )
    from ..hosts.kunluncode_goal_mode.guards import native_controller_cli_write_block
    from ..paths import resolve_runtime_root
    from ..registry import find_registry_goal
    from .turn import handle_turn_command
    from .turn_host_request import (
        prepare_turn_host_arguments,
        resolve_codex_role_workspace,
    )
    from .turn_registration import register_turn_commands
    from .turn_rendering import render_loopx_turn_execution_markdown

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "DEFAULT_DOMAIN": ("..bootstrap", "DEFAULT_DOMAIN"),
    "bootstrap_project": ("..bootstrap", "bootstrap_project"),
    "initialize_first_goal_storage": ("..bootstrap", "initialize_first_goal_storage"),
    "read_json_if_exists": ("..bootstrap", "read_json_if_exists"),
    "add_subcommand_format": ("..cli_runtime", "add_subcommand_format"),
    "_node_executable": ("..control_plane.effect_runtime", "_node_executable"),
    "canonical_digest": (
        "..control_plane.goals.source_session_registry_state",
        "canonical_digest",
    ),
    "GoalCreationConflictError": (
        "..control_plane.projects.identity",
        "GoalCreationConflictError",
    ),
    "default_goal_id": ("..control_plane.projects.identity", "default_goal_id"),
    "derive_goal_display_name": (
        "..control_plane.projects.identity",
        "derive_goal_display_name",
    ),
    "legacy_derive_goal_display_name": (
        "..control_plane.projects.identity",
        "legacy_derive_goal_display_name",
    ),
    "COMPLETE_TURN_HOST_REQUEST_SCHEMA": (
        "..control_plane.quota.turn_envelope",
        "COMPLETE_TURN_HOST_REQUEST_SCHEMA",
    ),
    "add_goal_todo": ("..control_plane.todos.mutation_api", "add_goal_todo"),
    "update_goal_todo": ("..control_plane.todos.mutation_api", "update_goal_todo"),
    "build_loopx_turn_command_validator": (
        "..control_plane.turn_driver.command_validation",
        "build_loopx_turn_command_validator",
    ),
    "normalize_host_argv": (
        "..control_plane.turn_driver.command_validation",
        "normalize_host_argv",
    ),
    "inspect_loopx_turn_journal": (
        "..control_plane.turn_driver.executor",
        "inspect_loopx_turn_journal",
    ),
    "find_loopx_turn_key_by_instance": (
        "..control_plane.turn_driver.journal_store",
        "find_loopx_turn_key_by_instance",
    ),
    "load_loopx_turn_plan_from_journal": (
        "..control_plane.turn_driver.journal_store",
        "load_loopx_turn_plan_from_journal",
    ),
    "native_controller_cli_write_block": (
        "..hosts.kunluncode_goal_mode.guards",
        "native_controller_cli_write_block",
    ),
    "resolve_runtime_root": ("..paths", "resolve_runtime_root"),
    "find_registry_goal": ("..registry", "find_registry_goal"),
    "handle_turn_command": (".turn", "handle_turn_command"),
    "prepare_turn_host_arguments": (
        ".turn_host_request",
        "prepare_turn_host_arguments",
    ),
    "resolve_codex_role_workspace": (
        ".turn_host_request",
        "resolve_codex_role_workspace",
    ),
    "register_turn_commands": (".turn_registration", "register_turn_commands"),
    "render_loopx_turn_execution_markdown": (
        ".turn_rendering",
        "render_loopx_turn_execution_markdown",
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


def _first_turn_args(
    args: argparse.Namespace, project: Path, goal_id: str, agent_id: str,
) -> argparse.Namespace:
    _ensure_runtime_imports()
    if (
        args.host_surface not in {None, "shell"} or args.thread_id or args.new_peer
        or args.available_capabilities or args.capability_route or args.fine_grained
        or args.include_command_pack_detail or args.slash_command_arguments is not None
    ):
        raise ValueError("start-goal --execute takes a local --goal-text and an independent check")
    host = args.execution_host or "generic-cli"
    if not args.validation_command_json:
        raise ValueError("start-goal --execute requires --validation-command-json")
    if args.write_dir is not None and host != "codex-cli":
        raise ValueError("--write-dir requires --host codex-cli.")
    host_args = []
    role_directory = args.codex_controller_worker_preview
    deadline = args.timeout_seconds
    if role_directory is not None:
        if host != "codex-cli" or deadline is None or not math.isfinite(deadline) or deadline <= 0:
            raise ValueError("The two-role first task requires --host codex-cli and a positive --timeout-seconds.")
        host_args.extend([
            "--codex-controller-worker-preview", str(role_directory), "--codex-sandbox", "workspace-write",
            "--context-strategy-mode", "off", "--timeout-seconds", str(deadline),
        ])
    elif deadline is not None:
        raise ValueError("--timeout-seconds for start-goal requires --codex-controller-worker-preview.")
    elif host == "codex-cli":
        # The first-task contract limits writes to the explicit --write-dir.
        host_args.extend(["--codex-sandbox", "read-only"])
    if host == "generic-cli":
        if not args.host_adapter_command_json:
            raise ValueError("Select --host codex-cli or supply --host-adapter-command-json for a generic adapter.")
        host_args = [
            "--host-adapter-request-schema", COMPLETE_TURN_HOST_REQUEST_SCHEMA,
            "--host-adapter-command-json", args.host_adapter_command_json,
        ]
    elif args.host_adapter_command_json is not None:
        raise ValueError("An adapter command requires --host generic-cli.")
    parser = argparse.ArgumentParser(prog="loopx", add_help=False)
    register_turn_commands(parser.add_subparsers(dest="command"), add_subcommand_format)
    return parser.parse_args([
        "turn", "run-once", "--goal-id", goal_id, "--agent-id", agent_id,
        "--project", str(project), "--host", host, *host_args,
        "--validation-command-json", args.validation_command_json, "--no-global-sync", "--execute",
    ])


def _first_task_executable(program: str, project: Path) -> str | None:
    if os.name == "nt":
        return shutil.which(program)
    if os.path.dirname(program):
        return shutil.which(os.path.join(project, program))
    project_path = os.pathsep.join(os.path.join(project, entry) for entry in os.get_exec_path())
    return shutil.which(program, path=project_path)


def _first_task_executable_available(program: str, project: Path) -> bool:
    # CreateProcess owns its broader search for relative names.
    return (os.name == "nt" and not Path(program).is_absolute()
            or _first_task_executable(program, project) is not None)


def _register_first_goal(
    *,
    registry_path: Path,
    runtime_root: Path,
    project: Path,
    goal_id: str,
    agent_id: str,
    objective: str,
    display_name: str | None,
    operation_id: str,
    write_scope: list[str],
) -> str | None:
    _ensure_runtime_imports()
    if not registry_path.exists():
        # The worker bridge needs local Node even when the Effect daemon is already running.
        _node_executable()
        try:
            receipt = bootstrap_project(
                project=project, registry_path=registry_path, runtime_root=runtime_root,
                goal_id=goal_id, objective=objective, display_name=display_name,
                domain=DEFAULT_DOMAIN, role="controller", parent_goal_id=None,
                state_file=None, goal_doc=None, adapter_kind="generic_project_goal_v0",
                adapter_status="connected", next_probe=None, spawn_allowed=False, max_children=0,
                allowed_domains=[], write_scope=write_scope, force=False, dry_run=False, sync_global=False,
                creation_operation_id=operation_id, initial_agent_id=agent_id,
            )
            if not receipt.get("ok"):
                raise RuntimeError(str(receipt.get("error") or "The Goal could not be registered"))
            return None
        except GoalCreationConflictError:
            # A concurrent publication may have completed the same operation.
            pass
    registry = read_json_if_exists(registry_path)
    goal = find_registry_goal(registry, goal_id)
    if goal is None or goal.get("creation_operation_id") != operation_id or goal.get("repo") != str(project):
        raise ValueError("This project is already connected. Use its original start request or inspect the existing goal.")
    resume = find_loopx_turn_key_by_instance(
        runtime_root, goal_id=goal_id, agent_id=agent_id, turn_instance_id=operation_id,
    )
    if resume is None:
        _node_executable()
    else:
        # A warm runtime can replay a saved result with no caller-side Node.
        recovery = inspect_loopx_turn_journal(
            runtime_root, goal_id=goal_id, agent_id=agent_id, turn_key=resume,
        )["recovery_decision"]
        if (isinstance(recovery, dict) and recovery.get("action") == "continue"
                and recovery.get("reinvoke_host") is True):
            _node_executable()
    initialize_first_goal_storage(runtime_root, goal, registry_path=registry_path, objective=objective)
    return resume


def _start_operation_id(identity_fields: Mapping[str, object], title: str | None) -> str:
    _ensure_runtime_imports()
    digest = canonical_digest({**identity_fields, "title": title})
    return "start-" + digest.removeprefix("sha256:")[:32]


def _resolve_first_turn_identity(
    *,
    explicit_display_name: str | None,
    objective: str,
    registered_goal: Mapping[str, Any] | None,
    identity_fields: Mapping[str, object],
) -> tuple[str | None, str]:
    _ensure_runtime_imports()
    display_name = explicit_display_name or derive_goal_display_name(objective)
    operation_id = _start_operation_id(identity_fields, display_name)
    if (
        explicit_display_name
        or registered_goal is None
        or registered_goal.get("creation_operation_id") == operation_id
    ):
        return display_name, operation_id
    # Upgrade compatibility (refs #10702): recognize Goals created under the
    # pre-#10702 auto-derived default title while rejecting explicitly named
    # Goals when --display-name is omitted on replay or retry.
    legacy_title = legacy_derive_goal_display_name(objective)
    legacy_operation_id = _start_operation_id(identity_fields, legacy_title)
    if (
        registered_goal.get("display_name") == legacy_title
        and registered_goal.get("creation_operation_id") == legacy_operation_id
    ):
        return legacy_title, legacy_operation_id
    return display_name, operation_id


def execute_managed_start(
    args: argparse.Namespace, *, runtime_root_arg: str | None, explicit_registry: Path | None,
) -> dict[str, Any]:
    _ensure_runtime_imports()
    project = Path(args.project).expanduser().resolve()
    objective = (args.goal_text or "").strip()
    if not project.is_dir() or not objective:
        raise ValueError("A project directory and non-empty goal text are required")
    registry_path = project / ".loopx/registry.json"
    if not registry_path.resolve().is_relative_to(project) or (
        explicit_registry is not None and explicit_registry.resolve() != registry_path.resolve()
    ):
        raise ValueError("start-goal --execute uses the selected project's local registry")
    goal_id = args.goal_id or default_goal_id(project)
    agent_id = args.agent_id or "local-worker"
    turn_args = _first_turn_args(args, project, goal_id, agent_id)
    blocked = native_controller_cli_write_block(turn_args)
    if blocked is not None:
        return blocked
    _, host_argv, _ = prepare_turn_host_arguments(
        turn_args, native_host_runner=None, native_session_binding_resolver=None,
        native_task_validator=None, validator_builder=build_loopx_turn_command_validator,
    )
    host_argv = normalize_host_argv(host_argv) if host_argv is not None else None
    validator_argv = json.loads(args.validation_command_json)
    registry = read_json_if_exists(registry_path)
    if not registry:
        if host_argv is None and shutil.which(turn_args.codex_bin) is None:
            raise ValueError("The Codex CLI executable is unavailable. Put codex on PATH and retry.")
        if host_argv is not None and not _first_task_executable_available(host_argv[0], project):
            raise ValueError("The task runner executable is unavailable. Check --host-adapter-command-json and retry.")
        if not _first_task_executable_available(validator_argv[0], project):
            raise ValueError("The independent checker executable is unavailable. Check --validation-command-json and retry.")
    runtime_root = resolve_runtime_root(
        registry or {"common_runtime_root": str(project / ".loopx/runtime")},
        runtime_root_arg, registry_path=registry_path,
    ).resolve()
    registered_goal = find_registry_goal(registry, goal_id)
    launch_identity: dict[str, object] = (
        {"adapter": host_argv} if host_argv is not None
        else {"host": turn_args.host, "binary": turn_args.codex_bin, "sandbox": turn_args.codex_sandbox}
    )
    write_scope: list[str] = []
    role_directory = turn_args.codex_controller_worker_preview
    raw_write_directory = role_directory if role_directory is not None else args.write_dir
    if raw_write_directory is not None:
        raw = Path(raw_write_directory)
        if raw.is_absolute():
            flag = "--codex-controller-worker-preview" if role_directory is not None else "--write-dir"
            raise ValueError(f"{flag} requires a project-relative directory.")
        if role_directory is not None:
            home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser().resolve()
            directory, scope = resolve_codex_role_workspace(project, raw, runtime_root, registry_path, home)
            launch_identity.update(codex_controller_worker_preview=str(directory),
                                   timeout_seconds=turn_args.timeout_seconds)
        else:
            from ..control_plane.turn_driver.codex_cli import codex_project_write_scope

            directory, scope = codex_project_write_scope(project, raw, runtime_root)
            checker = _first_task_executable(validator_argv[0], project)
            if checker is not None and (project / checker).resolve().is_relative_to(directory):
                raise ValueError("Keep the independent checker outside --write-dir.")
            turn_args.codex_write_dir = directory
            turn_args.codex_sandbox = "workspace-write"
            launch_identity["write_dir"] = str(directory)
        write_scope = [scope]
    display_name, operation_id = _resolve_first_turn_identity(
        explicit_display_name=args.display_name,
        objective=objective,
        registered_goal=registered_goal,
        identity_fields={
            "project": str(project), "runtime_root": str(runtime_root),
            "goal_id": goal_id, "agent_id": agent_id, "goal": objective,
            **launch_identity, "validator": validator_argv,
        },
    )
    if getattr(args, "retry_failed_turn", False):
        goal = find_registry_goal(registry, goal_id)
        if goal is None or goal.get("creation_operation_id") != operation_id or goal.get("repo") != str(project):
            raise ValueError("No matching first Turn. Use the original start-goal --execute request.")
        resume = find_loopx_turn_key_by_instance(
            runtime_root, goal_id=goal_id, agent_id=agent_id, turn_instance_id=operation_id,
        )
        if resume is None:
            raise ValueError("No saved first Turn. Use the original command without --retry-failed-turn.")
        inspection = inspect_loopx_turn_journal(
            runtime_root, goal_id=goal_id, agent_id=agent_id, turn_key=resume, retry_failed=True,
        )
        recovery = inspection["recovery_decision"]
        if not isinstance(recovery, dict) or recovery.get("action") not in {"continue", "return_existing"}:
            reason = recovery.get("reason") if isinstance(recovery, dict) else "recovery_decision_unavailable"
            raise ValueError(f"The saved first Turn could not be resumed ({reason}).")
        if recovery.get("reinvoke_host") is not False:
            raise ValueError("This recovery would rerun the worker. The saved-result retry does not permit that.")
        plan = load_loopx_turn_plan_from_journal(runtime_root, goal_id=goal_id, agent_id=agent_id, turn_key=resume)
        selected_todo = plan["route"].get("selected_todo") or {}
        todo_id = selected_todo.get("todo_id")
        if not todo_id:
            raise ValueError("The saved first Turn has no selected task.")
        turn_args.resume_turn_key = resume
        turn_args.retry_failed_turn = True
    else:
        resume = _register_first_goal(
            registry_path=registry_path, runtime_root=runtime_root, project=project,
            goal_id=goal_id, agent_id=agent_id, objective=objective,
            display_name=display_name, operation_id=operation_id, write_scope=write_scope,
        )
        todo = add_goal_todo(
            registry_path=registry_path, runtime_root_arg=str(runtime_root),
            goal_id=goal_id, role="agent", text=objective, priority="P1",
            claimed_by=agent_id, task_class="advancement_task", action_kind="advance",
            operation_id=f"{operation_id}:first-task", required_write_scopes=write_scope or None,
        )
        if not todo.get("ok") or not todo.get("todo_id"):
            raise RuntimeError("The goal was registered. Retry the same start request to recover its first task.")
        todo_id = str(todo["todo_id"])
        if resume is None:
            resume = find_loopx_turn_key_by_instance(
                runtime_root, goal_id=goal_id, agent_id=agent_id, turn_instance_id=operation_id,
            )
        if resume is not None:
            turn_args.resume_turn_key = resume
        else:
            claimed = update_goal_todo(
                registry_path=registry_path, runtime_root_arg=str(runtime_root),
                goal_id=goal_id, todo_id=todo_id, claimed_by=agent_id, agent_id=agent_id,
                claim_only=True, manage_execution=True, claim_operation_id=f"{operation_id}:first-claim",
            )
            if not claimed.get("ok"):
                raise RuntimeError(str(claimed.get("error") or "The first task could not be claimed"))
            turn_args.todo_id = todo_id
            turn_args.turn_instance_id = operation_id
    result: dict[str, Any] = {}
    handle_turn_command(
        turn_args, registry_path=registry_path, runtime_root_arg=str(runtime_root),
        output_format=lambda _args: "json", print_payload=lambda payload, *_: result.update(payload),
    )
    if (
        result.get("status") == "failed"
        and result.get("validation_stage") == "task_postcondition"
        and result.get("resume_turn_key")
    ):
        result["recommended_action"] = (
            "Once the independent checker is ready, repeat the original start-goal --execute command "
            "with --retry-failed-turn to check the saved result without rerunning the worker."
        )
    return {**result, "goal_id": goal_id, "agent_id": agent_id, "todo_id": todo_id,
            "turn_instance_id": operation_id}


def render_managed_start_markdown(payload: dict[str, object]) -> str:
    kind = payload.get("result_kind")
    if payload.get("status") != "committed" or kind not in ("validated_completion", "validated_progress"):
        rendered = render_loopx_turn_execution_markdown(payload)
        action, key = payload.get("recommended_action"), payload.get("resume_turn_key")
        if isinstance(action, str) and isinstance(key, str):
            return f"{rendered}\n\nTurn key: {key}\n{action}"
        return rendered
    line = (
        "Task completed and checked."
        if kind == "validated_completion"
        else "Checked progress saved."
    )
    evidence = payload.get("host_evidence")
    refs = evidence.get("work_evidence") if isinstance(evidence, dict) else None
    if not isinstance(refs, list):
        return line
    return "\n".join([line, "", *(f"- {ref}" for ref in refs if isinstance(ref, str))])

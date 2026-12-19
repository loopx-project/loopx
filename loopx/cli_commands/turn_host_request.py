"""Parse the existing CLI Host request before any Turn execution.

This is CLI argument transport and host-adapter binding.
The Turn driver retains admission, effects and settlement.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from ..control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission
from ..control_plane.turn_driver.executor import (
    JournaledRoleHostRunner, LaunchFinalizingHostRunner, RoleReceiptRemediation,
)
from ..control_plane.turn_driver.host_process_transport import HostRequestFinalizer


def resolve_turn_plan_configs(
    args: argparse.Namespace, registry_path: Path, decision: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Share one Goal policy revision within planning. Launch reads its own policy."""
    from ..capabilities.context_strategy import resolve_context_strategy_config
    from ..capabilities.turn_execution_config import read_turn_goal_policy

    policy = read_turn_goal_policy(registry_path, args.goal_id)
    strategy = resolve_context_strategy_config(
        cli_mode=getattr(args, "context_strategy_mode", None),
        cli_json=getattr(args, "context_strategy_json", None),
        goal_policy=policy or {},
        decision=decision if policy is not None else None,
    )
    return strategy, resolve_turn_argument_config(args, registry_path, decision, goal_policy=policy or {})


def resolve_turn_argument_config(
    args: argparse.Namespace, registry_path: Path, decision: Mapping[str, Any] | None,
    *, goal_policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    from ..capabilities.turn_execution_config import resolve_turn_execution_config_for_goal

    epoch = getattr(args, "epoch_prefetch_json", None)
    if epoch is False:
        epoch = {"enabled": False}
    elif not isinstance(epoch, Mapping) and decision is not None:
        epoch = decision.get("epoch_prefetch")
    return resolve_turn_execution_config_for_goal(
        registry_path=registry_path, goal_id=args.goal_id, goal_policy=goal_policy,
        managed_goal_continuation=getattr(args, "managed_goal_continuation", False),
        cli_fold_mode=getattr(args, "fold_mode", None),
        cli_semantic_unit_fold=getattr(args, "semantic_unit_fold_json", None),
        epoch_prefetch=epoch if isinstance(epoch, Mapping) else None,
        cli_research_mode=getattr(args, "research_mode", None),
        cli_research_mode_json=getattr(args, "research_mode_json", None),
    )


def prepare_turn_host_arguments(
    args: argparse.Namespace, *,
    native_host_runner: Callable[..., dict[str, Any]] | None,
    native_session_binding_resolver: Callable[[Mapping[str, Any]], dict[str, Any]] | None,
    native_task_validator: Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]] | None,
    validator_builder: Callable[..., Callable[..., Mapping[str, Any]]],
) -> tuple[Path, list[str] | None, Callable[..., Mapping[str, Any]] | None]:
    """Validate transport arguments before preparation can write authority state."""
    project = Path(args.project).expanduser().resolve()
    if args.host == "codex-app-server" and (
        native_host_runner is None or native_session_binding_resolver is None
    ):
        raise ValueError("app-server execution requires its original in-process Chat connection")
    if args.host not in {"codex-app-server", "oar"} and (
        native_host_runner is not None or native_session_binding_resolver is not None
    ):
        raise ValueError("a native Chat connection cannot replace a selected CLI host")
    raw_argv = None
    if args.host == "generic-cli":
        if args.host_command_json:
            raw_argv = json.loads(args.host_command_json)
            if not isinstance(raw_argv, list) or not all(
                isinstance(item, str) for item in raw_argv
            ):
                raise ValueError(
                    "--host-adapter-command-json must be a JSON string array"
                )
        elif args.host_command_json is not None or not getattr(args, "resume_turn_key", None):
            raise ValueError(
                "generic-cli requires --host-adapter-command-json "
                "(alias --host-command-json)"
            )
    else:
        if args.host_command_json:
            raise ValueError(f"{args.host} does not accept --host-command-json")
        if getattr(args, "host_adapter_request_schema", None):
            raise ValueError("--host-adapter-request-schema is only for generic-cli")
    if native_task_validator is not None and (
        args.host not in {"codex-app-server", "oar"} or native_host_runner is None
    ):
        raise ValueError("a native task validator cannot replace a selected CLI validator")
    task_validator = native_task_validator
    if args.validation_command_json:
        raw_validation_argv = json.loads(args.validation_command_json)
        if not isinstance(raw_validation_argv, list) or not all(
            isinstance(item, str) for item in raw_validation_argv
        ):
            raise ValueError(
                "--validation-command-json must be a JSON string array"
            )
        if task_validator is None:
            role_directory = getattr(args, "codex_controller_worker_preview", None)
            task_validator = validator_builder(
                raw_validation_argv,
                project=project,
                timeout_seconds=args.validation_timeout_seconds,
                failure_recovery_kind=args.validation_failure_kind,
                **({"role_workspace": project / role_directory} if role_directory is not None else {}),
            )
    return project, raw_argv, task_validator


def prepare_turn_host_request(
    args: argparse.Namespace, payload: Mapping[str, Any], *,
    native_host_runner: Callable[..., dict[str, Any]] | None,
    native_session_binding_resolver: Callable[[Mapping[str, Any]], dict[str, Any]] | None,
    native_task_validator: Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]] | None,
    validator_builder: Callable[..., Callable[..., Mapping[str, Any]]],
    recorded_execution_context: dict[str, Any] | None = None,
) -> tuple[Path, list[str] | None, Callable[..., Mapping[str, Any]] | None, dict[str, Any]]:
    planned_host = (
        cast(dict[str, Any], payload.get("host")) if isinstance(payload.get("host"), dict) else {}
    )
    if planned_host.get("kind") != args.host:
        raise ValueError("--host must match the journaled LoopX Turn plan")
    project, raw_argv, task_validator = prepare_turn_host_arguments(
        args, native_host_runner=native_host_runner,
        native_session_binding_resolver=native_session_binding_resolver,
        native_task_validator=native_task_validator, validator_builder=validator_builder,
    )
    from ..control_plane.turn_driver.driver import read_turn_execution_context

    context = recorded_execution_context if recorded_execution_context is not None else read_turn_execution_context(payload)
    return project, raw_argv, task_validator, context


def codex_role_iteration_context(requested: str | None, predecessor: str | None) -> str:
    from ..control_plane.turn_driver.turn_journal_runtime import resolve_codex_role_configuration

    profile = resolve_codex_role_configuration(requested=requested, predecessor=predecessor)
    return str(profile["iteration_context"])


def resolve_codex_role_workspace(
    project: Path, directory: Path, runtime_root: Path, registry_path: Path, home: Path,
) -> tuple[Path, str]:
    from ..control_plane.turn_driver.codex_cli import codex_project_write_scope

    workspace, scope = codex_project_write_scope(project, directory, runtime_root)
    if (not workspace.is_dir() or registry_path.resolve().is_relative_to(workspace)
            or home.is_relative_to(workspace) or workspace.is_relative_to(home)):
        raise ValueError("native role workspace must exist outside Core and native profile state")
    return workspace, scope


class CodexRoleValidationIncompatible(ValueError):
    """The canonical validation plan is known and cannot run in scoped Codex roles."""


def read_role_task_validation(
    args: argparse.Namespace, *, registry_path: Path, runtime_root: Path, todo_id: str,
) -> dict[str, Any]:
    from ..control_plane.goals.acceptance import read_task_validation_source

    project = Path(args.project).expanduser().resolve()
    source = read_task_validation_source(registry_path=registry_path, runtime_root=runtime_root,
        goal_id=args.goal_id, agent_id=args.agent_id, todo_id=todo_id, workspace=project, allow_observation=True)
    plan: dict[str, Any] = source["plan"]
    if plan["state"] == "unbound" and plan.get("reason") == "no_declaration":
        raise CodexRoleValidationIncompatible("the selected task needs its existing independent argv validation declaration")
    effects = plan["effects"]
    if plan["source"] == "todo_validation" and len(effects) == 1:
        argv = effects[0]["validation_argv"]
        if argv is not None:
            if not isinstance(argv, list) or not all(isinstance(argument, str) for argument in argv):
                raise ValueError("the canonical role validation plan returned invalid argv")
            if len(argv) == 1:
                return plan
    # An argv argument can itself be a program under the Worker's writable root.
    raise CodexRoleValidationIncompatible(
        "the scoped Codex role requires one owner-declared independent executable without arguments"
    )


def bind_role_task_validation(
    args: argparse.Namespace, *, registry_path: Path, runtime_root: Path, todo_id: str | None,
) -> None:
    is_codex_role = args.host == "codex-cli" and args.codex_controller_worker_preview is not None
    is_oar_managed = args.host == "oar" and bool(getattr(args, "oar_runtime", None))
    if (not is_codex_role and not is_oar_managed) or not todo_id:
        raise ValueError(
            "--validation-from-task requires an exact Todo and scoped Codex role workspace or OAR runtime"
        )
    try:
        plan = read_role_task_validation(args, registry_path=registry_path, runtime_root=runtime_root, todo_id=todo_id)
    except CodexRoleValidationIncompatible as exc:
        if args.expect_role_launch_fingerprint is not None:
            raise CodexRoleReviewChangedError(str(exc)) from exc
        raise
    effect = plan["effects"][0]
    args.role_task_validation = plan
    args.validation_command_json = json.dumps(effect["validation_argv"])
    args.validation_timeout_seconds = effect["validation_timeout_seconds"] or 20


def _resolve_codex_role_launch(
    args: argparse.Namespace, *, project: Path, runtime_root: Path,
    registry_path: Path, has_validator: bool, terminal_role_replay: bool = False,
) -> dict[str, Any]:
    timeout = args.timeout_seconds
    if (args.host != "codex-cli" or args.execution_mode != "isolated-headless"
            or args.codex_sandbox != "workspace-write"
            or timeout is None or not math.isfinite(timeout) or timeout <= 0
            or (not has_validator and not terminal_role_replay)):
        raise ValueError(
            "Codex role preview requires the isolated Codex host, workspace-write, a positive deadline and a validator"
        )
    if any(getattr(args, key, None) for key in (
        "codex_operation_tools", "codex_mcp_server_json", "quiet_turn", "epoch_prefetch_json", "semantic_unit_fold_json",
        "fold_mode", "research_mode", "research_mode_json",
    )):
        raise ValueError("Codex role preview cannot combine with another native tool or context strategy")
    from ..control_plane.turn_driver.codex_sessions import codex_session_profile_digest
    from ..registry import find_registry_goal, load_registry, resolve_state_file

    home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser().resolve()
    workspace, scope = resolve_codex_role_workspace(
        project, args.codex_controller_worker_preview, runtime_root, registry_path, home,
    )
    executable = shutil.which(args.codex_bin)
    if executable is None:
        raise ValueError("Codex CLI executable is unavailable")
    executable = str(Path(executable).resolve())
    goal = find_registry_goal(load_registry(registry_path), args.goal_id)
    if goal is None:
        raise ValueError("native role preview requires the original registered Goal")
    state = resolve_state_file(Path(goal["repo"]), goal.get("state_file"))
    if state is not None and state.resolve().is_relative_to(workspace):
        raise ValueError("native role workspace overlaps the original Goal state")
    native_profile = codex_session_profile_digest(project=workspace, codex_bin=executable, home=home,
        model=args.codex_model, reasoning_effort=args.codex_reasoning_effort, sandbox="workspace_only")
    return {"workspace": workspace, "write_scope": scope, "codex_bin": executable, "model": args.codex_model,
        "profile_digest": native_profile, "reasoning_effort": args.codex_reasoning_effort, "timeout_seconds": timeout,
        "goal_identity": (goal.get("goal_instance_id"), goal.get("creation_operation_id"))}


def preflight_codex_role_launch(args: argparse.Namespace, *, registry_path: Path, runtime_root: Path) -> str | None:
    """Reject invalid fresh profile inputs before any Turn start effects."""
    from ..control_plane.turn_driver.command_validation import build_loopx_turn_command_validator

    # Binding reads the same sources again after the hooks and work selection.
    options = _resolve_codex_role_launch(
        args, project=Path(args.project).expanduser().resolve(), runtime_root=runtime_root,
        registry_path=registry_path, has_validator=bool(args.validation_command_json),
    )
    prepare_turn_host_arguments(
        args, native_host_runner=None, native_session_binding_resolver=None, native_task_validator=None,
        validator_builder=build_loopx_turn_command_validator,
    )
    validation = getattr(args, "role_task_validation", None)
    if validation is None or not args.turn_instance_id:
        return None
    from ..turn_identity import normalize_turn_instance_id

    args.reviewed_role_profile = (options["profile_digest"], options["goal_identity"])
    return hashlib.sha256(json.dumps([
        str(registry_path.resolve()), str(runtime_root.resolve()), args.goal_id,
        options["goal_identity"], args.agent_id,
        normalize_turn_instance_id(args.turn_instance_id), validation["todo_id"],
        validation["task_basis_sha256"], validation["observation"]["basis_sha256"],
        options["profile_digest"], options["write_scope"], options["timeout_seconds"],
        args.context_strategy_mode, args.codex_controller_worker_continue_from, args.codex_controller_input,
    ], separators=(",", ":")).encode()).hexdigest()


def bind_codex_role_preview(
    args: argparse.Namespace, plan: dict[str, Any], *, project: Path,
    runtime_root: Path, registry_path: Path, has_validator: bool,
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    terminal_role_replay: bool = False,
) -> dict[str, Any] | None:
    host = plan["host"]
    pinned = host.get("codex_role_preview")
    directory = getattr(args, "codex_controller_worker_preview", None)
    predecessor = getattr(args, "codex_controller_worker_continue_from", None)
    operator_input = getattr(args, "codex_controller_input", False)
    if directory is None:
        if predecessor is not None or operator_input:
            raise ValueError("Native role continuity and input require the original preview workspace")
        return {"digest": None} if pinned is not None else None
    if getattr(args, "resume_turn_key", None):
        if pinned is None:
            raise ValueError("cannot change the original Turn to the native role preview")
        if predecessor is not None and predecessor != host.get("codex_role_predecessor"):
            raise ValueError("cannot change the original native role predecessor")
        predecessor = host.get("codex_role_predecessor")
        if operator_input and host.get("codex_role_operator_input") is not True:
            raise ValueError("Cannot enable operator input on the original Turn")
        operator_input = host.get("codex_role_operator_input") is True
    from ..control_plane.turn_driver.journal_store import TURN_KEY_RE

    if predecessor is not None and not TURN_KEY_RE.fullmatch(predecessor):
        raise ValueError("Native role continuation requires an exact predecessor Turn key")
    if predecessor is not None and predecessor == plan["transaction"]["turn_key"]:
        raise ValueError("Native role continuation requires a new Turn identity")
    if getattr(args, "resume_turn_key", None):
        codex_role_iteration_context(args.iteration_context, predecessor)
    options = _resolve_codex_role_launch(args, project=project, runtime_root=runtime_root,
        registry_path=registry_path, has_validator=has_validator, terminal_role_replay=terminal_role_replay)
    native_profile = options["profile_digest"]
    if terminal_role_replay:
        # The recorded native profile binds the resolved workspace without the validator.
        if native_profile != host.get("codex_role_native_profile"):
            raise ValueError("native role preview options differ from the original Turn")
        return {"digest": None}
    goal_identity = options.pop("goal_identity")
    reviewed = getattr(args, "reviewed_role_profile", None)
    if reviewed is not None and reviewed != (native_profile, goal_identity):
        raise ValueError("the reviewed native profile or Goal changed during Turn preparation")
    identity = f'{native_profile}:{options["timeout_seconds"]}'
    owned_validation = getattr(args, "role_task_validation", None)
    if owned_validation is not None:
        identity += ":" + owned_validation["observation"]["basis_sha256"]
    digest = hashlib.sha256(identity.encode()).hexdigest()
    if pinned is not None and digest != pinned:
        raise ValueError("native role preview options differ from the original Turn")
    creation_binding = host.get("codex_role_creation_binding")
    if goal_admission is not None and (pinned is None or creation_binding is not None):
        from ..control_plane.turn_driver.codex_role_continuity import role_creation_binding

        current_binding = role_creation_binding(runtime_root, goal_admission)
        if pinned is not None and creation_binding != current_binding:
            raise ValueError("The original native role Goal creation no longer matches")
        creation_binding = current_binding
        if predecessor is not None and creation_binding is None and plan.get("goal_ref") is None:
            raise ValueError("Native role continuation requires the original canonical Goal creation")
    if operator_input:
        from ..control_plane.turn_driver.host_process_transport import HOST_PROCESS_RECORD_ENV

        if not args.execute and pinned is None and plan.get("goal_ref") is None:
            # Preview has no launch witness. Execution still verifies the current registration.
            from ..control_plane.turn_driver.codex_role_continuity import role_creation_receipt_binding

            creation_binding = role_creation_receipt_binding(runtime_root, registry_path, args.goal_id, goal_identity[1])
        if creation_binding is None and plan.get("goal_ref") is None:
            raise ValueError("Native role input requires the original canonical Goal creation")
        if os.environ.get(HOST_PROCESS_RECORD_ENV):
            raise ValueError("Native role input requires separately supervised local Host calls")
    if pinned is None:
        plan["host"] = {**host, "codex_role_preview": digest, "codex_role_native_profile": native_profile,
            **({"codex_role_creation_binding": creation_binding} if creation_binding is not None else {}),
            **({"codex_role_operator_input": True} if operator_input else {}),
            **({"codex_role_predecessor": predecessor} if predecessor is not None else {})}
    return {"digest": digest, "predecessor": predecessor, "creation_binding": creation_binding,
        **({"operator_input_root": runtime_root} if operator_input else {}), **options}


class CodexRoleReviewChangedError(ValueError):
    code = "codex_role_review_changed"


class CodexRoleContextStrategyError(ValueError):
    code = "codex_role_context_strategy_incompatible"


def require_codex_role_preview_context_strategy(strategy: Mapping[str, object]) -> None:
    if strategy.get("mode") != "off":
        raise CodexRoleContextStrategyError("Codex role preview cannot adopt an automatic context strategy")


def build_codex_role_host_runner(
    options: dict[str, Any], admission: FirstPartyHostGoalAdmission, *, runtime_root: Path,
) -> JournaledRoleHostRunner:
    from ..control_plane.turn_driver.codex_roles import recover_codex_role_result, run_codex_roles

    predecessor = options.get("predecessor")
    inherited_sessions = None

    def prepare(request):
        nonlocal inherited_sessions
        from ..control_plane.turn_driver.codex_role_continuity import resolve_role_predecessor

        home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser().resolve()
        inherited_sessions = resolve_role_predecessor(request, runtime_root=runtime_root, turn_key=predecessor,
            workspace=options["workspace"], home=home, profile=options["profile_digest"],
            creation_binding=options["creation_binding"])

    def run(request, record_observation, receipt_remediation: RoleReceiptRemediation):
        if predecessor is not None and inherited_sessions is None:
            raise ValueError("The original native role pair was not qualified for this Turn")
        return run_codex_roles(request, admission=admission, record_observation=record_observation,
            receipt_remediation=receipt_remediation, inherited_sessions=inherited_sessions,
            **{key: value for key, value in options.items() if key not in {"digest", "predecessor", "creation_binding"}})

    def recover(request, observation):
        home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser().resolve()
        return recover_codex_role_result(request, observation, workspace=options["workspace"], home=home)

    return JournaledRoleHostRunner(run, options["digest"], options.get("write_scope"), recover,
        prepare if predecessor is not None else None)


def build_codex_cli_host_runner(
    args: argparse.Namespace, *, runtime_root: Path, project: Path,
    registry_path: Path, goal_ref: Mapping[str, object] | None,
    goal_admission: FirstPartyHostGoalAdmission | None,
    current_launch_decision: Callable[[Path], Mapping[str, Any]],
    run_codex_cli_host: Callable[..., dict[str, Any]],
    on_session_stored: Callable[[dict[str, Any]], None] | None = None,
    on_usage_observed: Callable[[Mapping[str, Any]], None] | None = None,
) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    """Bind the existing Codex adapter; resolve options/admission only at launch."""
    operation_tools = getattr(args, "codex_operation_tools", False)

    def run_built_in_host(
        request: Mapping[str, Any],
        finalize_request: HostRequestFinalizer | None = None,
        checkpoint: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        options = {
            "runtime_root": runtime_root,
            "project": project,
            "codex_bin": args.codex_bin,
            "sandbox": "read-only" if operation_tools and args.codex_sandbox is None else args.codex_sandbox,
            "model": args.codex_model,
            "reasoning_effort": args.codex_reasoning_effort,
            "mcp_server": args.codex_mcp_server_json,
            "timeout_seconds": None if args.timeout_seconds is None else max(1.0, args.timeout_seconds - 5.0),
        }
        options["goal_admission"] = (
            goal_admission or FirstPartyHostGoalAdmission.for_plan(
                registry_path=registry_path, goal_id=args.goal_id,
                planned_goal_ref=goal_ref, agent_id=args.agent_id,
            )
        ).with_launch_decision(current_launch_decision)
        if checkpoint is not None:
            options["checkpoint"] = checkpoint
        if operation_tools:
            from ..control_plane.turn_driver.codex_operation_host import (
                run_codex_operation_host,
            )

            return run_codex_operation_host(
                request,
                registry_path=registry_path,
                confirmed_operation_id=getattr(
                    args, "codex_confirmed_operation_id", None
                ),
                source_route=getattr(
                    args, "codex_operation_source_route_json", None
                ),
                operation_request_file=(Path(args.operation_request_file)
                    if getattr(args, "operation_request_file", None) else None),
                operation_request_sha256=getattr(args, "operation_request_sha256", None),
                **options,
            )
        if (directory := getattr(args, "codex_write_dir", None)) is not None:
            options["write_directory"] = directory
        optional_options = {
            "agent_choice": getattr(args, "_codex_agent_choice", None),
            "on_session_stored": on_session_stored,
            "on_usage_observed": on_usage_observed,
            "finalize_request": finalize_request,
        }
        strategy = request.get("context_strategy_contract") or {}
        handoff = strategy.get("handoff_receipt") or {}
        if handoff.get("adopted_operator") == "EpochReset":
            from ..capabilities.context_strategy import read_context_strategy_state
            from ..control_plane.turn_driver.driver import turn_host_lineage

            lineage = turn_host_lineage(request)
            session = request.get("session") or {}
            policy = session.get("context_policy") or {}
            if policy.get("mode") == "fresh":
                state = read_context_strategy_state(
                    runtime_root, **lineage, session_scope=str(policy.get("binding_scope") or "todo"),
                )
                backup = state.get("prior_session_binding_backup") or {}
                if backup and backup.get("candidate_turn_key") == request.get("turn_key"):
                    optional_options["epoch_binding_backup"] = backup
        if any(option is not None for option in optional_options.values()):
            import inspect

            try:
                parameters = inspect.signature(run_codex_cli_host).parameters
                accepts_keywords = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values())
            except (TypeError, ValueError):
                parameters = {"finalize_request": None}
                accepts_keywords = False
            for name, option in optional_options.items():
                if option is not None and (name in parameters or accepts_keywords):
                    options[name] = option
        return run_codex_cli_host(request, registry_path=registry_path, **options)

    return run_built_in_host if operation_tools else LaunchFinalizingHostRunner(run_built_in_host)

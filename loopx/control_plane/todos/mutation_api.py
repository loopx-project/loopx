"""Todo input transport shared by App and the compatibility facade.

Canonical transactions remain owned by the typed provider adapters.
Unmigrated Goals fail with the common migration-required result.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ...agent_registry import registered_agent_ids_from_registry
from .contract import (
    TODO_STATUS_OPEN,
    normalize_todo_id,
    normalize_todo_status,
    require_todo_excluded_agents,
)
from .active_state_editing import TODO_SECTION_HEADINGS
from .addition import require_replan_successor_scope
from . import completion_validation as completion_validation_module
from .completion_validation_projection import completion_validation_declaration
from .text import plan_todo_priority
from .contract import plan_todo_creation_scope
from ..coordination.local_authority import claim_canonical_todo_if_promoted
from .provider_update import update_canonical_todo_if_promoted
from .update_intent import (
    MonitorMetadataInput,
    MonitorPollObservation,
    build_canonical_update_intent,
)
from .provider_create import create_canonical_todo_if_promoted
from .provider_terminal_lifecycle import route_terminal_call
from ...paths import effective_runtime_root
from .completed_archive import (
    ARCHIVE_COMPLETED_DEFAULT_MAX_ACTIVE_DONE,
)


def add_goal_todo(
    *,
    registry_path: Path,
    goal_id: str,
    runtime_root_arg: str | None = None,
    role: str,
    text: str,
    priority: str | None = None,
    status: str | None = None,
    note: str | None = None,
    task_class: str | None = None,
    action_kind: str | None = None,
    task_domain: str | None = None,
    capability_binding_ref: str | None = None,
    task_repository: str | None = None,
    continuation_policy: str | None = None,
    required_write_scopes: list[str] | None = None,
    required_capabilities: list[str] | None = None,
    target_capabilities: list[str] | None = None,
    explore_result_node_refs: list[str] | None = None,
    decision_scope: Any = None,
    required_decision_scopes: Any = None,
    supervise_recommendation: Any = None,
    claimed_by: str | None = None,
    bound_agent: str | None = None,
    goal_bound: bool = False,
    blocks_agent: str | None = None,
    excluded_agents: list[str] | None = None,
    global_gate: bool = False,
    agent_id: str | None = None,
    unblocks_todo_id: str | None = None,
    replan_obligation_id: str | None = None,
    resume_when: str | None = None,
    validation_command: str | None = None,
    validation_command_json: str | None = None,
    validation_label: str | None = None,
    validation_timeout_seconds: int | None = None,
    monitor_metadata: dict[str, Any] | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
    dry_run: bool = False,
    operation_id: str | None = None,
    expected_provider_revision: str | None = None,
    expected_registry_sha256: str | None = None,
    routing_registry_witness: dict[str, str] | None = None,
    expected_store_identity: str | None = None,
) -> dict[str, Any]:
    from ..runtime.runtime_projection_route import resolve_goal_command_source

    # A global registry is a read model. Canonical creates belong to the Goal's
    # declared source, the same route Todo list already uses.
    registry_path, runtime_root_arg = resolve_goal_command_source(
        registry_path, runtime_root_arg, goal_id,
    )
    shadow_runtime_root = effective_runtime_root(registry_path, runtime_root_arg)
    if role not in TODO_SECTION_HEADINGS:
        raise ValueError("todo role must be one of: user, agent")
    if role != "agent" and required_decision_scopes is not None:
        raise ValueError("required_decision_scopes is only valid for agent todos")
    replan_obligation_id = require_replan_successor_scope(
        role=role,
        task_class=task_class,
        claimed_by=claimed_by,
        obligation_id=replan_obligation_id,
        action_kind=action_kind,
        target_key=(monitor_metadata or {}).get("target_key"),
        explore_result_node_refs=explore_result_node_refs,
    )
    normalized_status = normalize_todo_status(status) if status else TODO_STATUS_OPEN
    if not normalized_status:
        raise ValueError("todo status must be one of: open, done, blocked, deferred")
    priority_plan = plan_todo_priority({}, {"text": text, **({"priority": priority} if priority is not None else {})})
    todo_text = str(priority_plan["text"])
    if validation_command and validation_command_json:
        raise ValueError(
            "--validation-command and --validation-command-json are mutually "
            "exclusive; declare the validation command in exactly one form"
        )
    validation_argv = completion_validation_module.normalize_validation_command_json(
        validation_command_json
    )
    if validation_timeout_seconds is not None:
        if not validation_command and validation_argv is None:
            raise ValueError(
                "--validation-timeout-seconds requires --validation-command "
                "or --validation-command-json"
            )
        if not (
            1 <= validation_timeout_seconds
            <= completion_validation_module.COMPLETION_VALIDATION_TIMEOUT_MAX_SECONDS
        ):
            raise ValueError(
                "--validation-timeout-seconds must be between 1 and "
                f"{completion_validation_module.COMPLETION_VALIDATION_TIMEOUT_MAX_SECONDS}"
            )
    registered_agents = registered_agent_ids_from_registry(registry_path, goal_id)
    effective_excluded_agents = (
        require_todo_excluded_agents(excluded_agents)
        if excluded_agents is not None
        else None
    )
    authoring_scope = plan_todo_creation_scope(
        role=role, goal_id=goal_id, registered_agents=registered_agents,
        unblocks_todo_id=normalize_todo_id(unblocks_todo_id),
        unblocks_todo_id_declared=bool(unblocks_todo_id),
        monitor_metadata=monitor_metadata,
        intent={
            "task_class": task_class, "status": status, "actor_agent_id": agent_id,
            "claimed_by": claimed_by, "bound_agent": bound_agent, "goal_bound": goal_bound,
            "blocks_agent": blocks_agent, "global_gate": global_gate,
            "excluded_agents": effective_excluded_agents, "resume_when": resume_when,
            "task_repository": task_repository, "task_domain": task_domain,
            "capability_binding_ref": capability_binding_ref,
        },
    )
    # The shared plan already validates and normalizes both identities from
    # this registry snapshot; the transaction still rechecks its own source.
    effective_claimed_by = authoring_scope["claimed_by"]
    effective_agent_id = authoring_scope["actor_agent_id"]
    effective_blocks_agent = authoring_scope["blocks_agent"]
    effective_bound_agent = authoring_scope["bound_agent"]
    effective_goal_bound = authoring_scope["goal_bound"]
    normalized_unblocks_todo_id = authoring_scope["unblocks_todo_id"]
    normalized_resume_when = authoring_scope["normalized_resume_when"]
    normalized_monitor_metadata = authoring_scope["monitor_metadata"]
    return create_canonical_todo_if_promoted(
        operation_id=operation_id,
        expected_provider_revision=expected_provider_revision,
        expected_registry_sha256=expected_registry_sha256,
        routing_registry_witness=routing_registry_witness,
        expected_store_identity=expected_store_identity,
        registry_path=registry_path,
        runtime_root=shadow_runtime_root,
        goal_id=goal_id,
        role=role,
        text=todo_text,
        status=normalized_status,
        actor_agent_id=effective_agent_id or effective_claimed_by,
        claimed_by=effective_claimed_by,
        metadata={
            "priority": priority_plan["priority"],
            "title": priority_plan["title"],
            "task_class": task_class,
            "action_kind": action_kind,
            "task_domain": task_domain,
            "capability_binding_ref": capability_binding_ref,
            "task_repository": task_repository,
            "continuation_policy": continuation_policy,
            "required_write_scopes": required_write_scopes,
            "required_capabilities": required_capabilities,
            "target_capabilities": target_capabilities,
            "explore_result_node_refs": explore_result_node_refs,
            "decision_scope": decision_scope,
            "required_decision_scopes": required_decision_scopes,
            "bound_agent": effective_bound_agent,
            "goal_bound": True if role == "user" and effective_goal_bound else None,
            "blocks_agent": effective_blocks_agent,
            "excluded_agents": effective_excluded_agents,
            "global_gate": True if global_gate else None,
            "unblocks_todo_id": normalized_unblocks_todo_id,
            "replan_obligation_id": replan_obligation_id,
            "resume_when": normalized_resume_when,
            "validation_command": validation_command,
            "validation_command_argv": validation_argv,
            "validation_label": validation_label,
            "validation_timeout_seconds": validation_timeout_seconds,
            **normalized_monitor_metadata,
            "note": note,
        },
        project=project,
        state_file=state_file,
        dry_run=dry_run,
    )


def _update_completion_validation_declaration(
    *, validation_command: str | None, validation_command_json: str | None,
    validation_label: str | None, validation_timeout_seconds: int | None,
    update_operation_id: str | None, update_expected_provider_revision: str | None,
    agent_id: str | None,
) -> dict[str, Any] | None:
    """Decode the optional revision declaration before either mutation route."""
    if validation_command and validation_command_json:
        raise ValueError(
            "--validation-command and --validation-command-json are mutually exclusive"
        )
    validation_argv = completion_validation_module.normalize_validation_command_json(
        validation_command_json
    )
    validation_revision_requested = any(
        value is not None
        for value in (
            validation_command,
            validation_command_json,
            validation_label,
            validation_timeout_seconds,
        )
    )
    validation_revision_declaration = None
    if validation_revision_requested:
        if bool(validation_command) == (validation_argv is not None):
            raise ValueError(
                "completion validation revision requires exactly one command form"
            )
        if validation_timeout_seconds is not None and not (
            1 <= validation_timeout_seconds
            <= completion_validation_module.COMPLETION_VALIDATION_TIMEOUT_MAX_SECONDS
        ):
            raise ValueError(
                "--validation-timeout-seconds must be between 1 and "
                f"{completion_validation_module.COMPLETION_VALIDATION_TIMEOUT_MAX_SECONDS}"
            )
        if not update_operation_id or not update_expected_provider_revision or not agent_id:
            raise ValueError(
                "completion validation revision requires update operation id, "
                "expected provider revision, and actor agent id"
            )
        validation_revision_declaration = (
            completion_validation_declaration(
                {
                    "validation_command": validation_command,
                    "validation_command_argv": validation_argv,
                    "validation_label": validation_label,
                    "validation_timeout_seconds": validation_timeout_seconds,
                }
            )
        )
        if validation_revision_declaration is None:
            raise ValueError("completion validation revision declaration is empty")
    return validation_revision_declaration


def update_goal_todo(
    *,
    registry_path: Path,
    goal_id: str,
    runtime_root_arg: str | None = None,
    todo_id: str,
    text: str | None = None,
    priority: str | None = None,
    clear_priority: bool = False,
    status: str | None = None,
    role: str | None = None,
    note: str | None = None,
    validation_command: str | None = None,
    validation_command_json: str | None = None,
    validation_label: str | None = None,
    validation_timeout_seconds: int | None = None,
    evidence: str | None = None,
    reason: str | None = None,
    task_class: str | None = None,
    action_kind: str | None = None,
    task_domain: str | None = None,
    task_repository: str | None = None,
    continuation_policy: str | None = None,
    required_write_scopes: list[str] | None = None,
    required_capabilities: list[str] | None = None,
    target_capabilities: list[str] | None = None,
    explore_result_node_refs: list[str] | None = None,
    append_explore_result_node_refs: list[str] | None = None,
    decision_scope: Any = None,
    required_decision_scopes: Any = None,
    supervise_recommendation: Any = None,
    claimed_by: str | None = None,
    bound_agent: str | None = None,
    goal_bound: bool = False,
    blocks_agent: str | None = None,
    clear_blocks_agent: bool = False,
    excluded_agents: list[str] | None = None,
    clear_excluded_agents: bool = False,
    global_gate: bool = False, clear_global_gate: bool = False,
    agent_id: str | None = None, authority_reason: str | None = None,
    unblocks_todo_id: str | None = None,
    successor_todo_ids: list[str] | None = None,
    resume_when: str | None = None,
    clear_resume_when: bool = False,
    no_followup: bool | None = None,
    monitor_metadata: MonitorMetadataInput = None,
    enforce_monitor_boundedness: bool = True,
    monitor_gate_scope_guard: bool = False,
    clear_claim: bool = False,
    claim_only: bool = False,
    claim_operation_id: str | None = None,
    manage_execution: bool = False,
    claim_expected_provider_revision: str | None = None,
    claim_expected_registry_sha256: str | None = None,
    update_operation_id: str | None = None,
    update_expected_provider_revision: str | None = None,
    update_expected_registry_sha256: str | None = None,
    routing_registry_witness: dict[str, str] | None = None,
    task_lease_idempotency_key: str | None = None,
    task_lease_expected_version: int | None = None,
    require_lease_idempotency_key: str | None = None,
    require_lease_expected_version: int | None = None,
    ttl_seconds: int | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
    dry_run: bool = False,
    require_active_goal: bool = False,
) -> dict[str, Any]:
    if priority is not None and clear_priority:
        raise ValueError("provide either priority or clear_priority, not both")
    from ..runtime.runtime_projection_route import resolve_goal_command_source

    registry_path, runtime_root_arg = resolve_goal_command_source(
        registry_path, runtime_root_arg, goal_id,
    )
    shadow_runtime_root = effective_runtime_root(registry_path, runtime_root_arg)
    validation_revision_declaration = _update_completion_validation_declaration(
        validation_command=validation_command, validation_command_json=validation_command_json,
        validation_label=validation_label, validation_timeout_seconds=validation_timeout_seconds,
        update_operation_id=update_operation_id,
        update_expected_provider_revision=update_expected_provider_revision, agent_id=agent_id,
    )
    if claim_only and any(value is not None for value in (
        update_operation_id, update_expected_provider_revision, update_expected_registry_sha256,
    )):
        raise ValueError("Todo update identity and review basis cannot be used for todo claim")
    if not (claim_only and manage_execution) and (
            claim_expected_provider_revision is not None or claim_expected_registry_sha256 is not None):
        raise ValueError("A Todo claim review basis requires a managed claim")
    if excluded_agents and clear_excluded_agents:
        raise ValueError(
            "todo update accepts either excluded_agents or clear_excluded_agents, not both"
        )
    if blocks_agent and clear_blocks_agent:
        raise ValueError("todo update accepts either blocks_agent or clear_blocks_agent, not both")
    if bound_agent and goal_bound:
        raise ValueError("todo update accepts either bound_agent or goal_bound, not both")
    if task_lease_expected_version is not None and task_lease_idempotency_key is None:
        raise ValueError(
            "--task-lease-expected-version requires --task-lease-idempotency-key"
        )
    if require_lease_expected_version is not None and require_lease_idempotency_key is None:
        raise ValueError(
            "--require-lease-expected-version requires --require-lease-idempotency-key"
        )
    if require_lease_idempotency_key is not None and (
            task_lease_idempotency_key is not None or ttl_seconds is not None):
        raise ValueError(
            "a bound recovery claim verifies the observed lease and allocates "
            "no lease; it cannot combine with --task-lease-* or --ttl-seconds"
        )
    if not claim_only and ttl_seconds is not None:
        raise ValueError("ttl_seconds is supported only by todo claim")
    if claim_only:
        if ttl_seconds is not None and (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, int)
            or ttl_seconds <= 0
            or ttl_seconds > 86400
        ):
            raise ValueError("ttl seconds must be between 1 and 86400")
        unsupported_claim_values = (
            text, priority, clear_priority or None, status, note,
            validation_command, validation_command_json, validation_label,
            validation_timeout_seconds, evidence, reason, task_class, action_kind,
            task_domain, task_repository, continuation_policy,
            required_write_scopes, required_capabilities, target_capabilities,
            explore_result_node_refs, append_explore_result_node_refs, decision_scope, required_decision_scopes,
            bound_agent, blocks_agent, excluded_agents, unblocks_todo_id,
            successor_todo_ids, resume_when, no_followup, monitor_metadata,
        )
        if (
            any(value is not None and value is not False for value in unsupported_claim_values)
            or goal_bound
            or clear_blocks_agent
            or clear_excluded_agents
            or global_gate
            or clear_global_gate
            or clear_resume_when
            or clear_claim
        ):
            raise ValueError(
                "todo claim only accepts todo_id, claimed_by, agent_id, optional role, "
                "project, state_file, and dry_run"
            )
        return claim_canonical_todo_if_promoted(
            registry_path=registry_path,
            runtime_root=shadow_runtime_root,
            goal_id=goal_id,
            todo_id=normalize_todo_id(todo_id) or todo_id,
            role=role,
            claimed_by=claimed_by or "",
            actor_agent_id=agent_id,
            dry_run=dry_run,
            operation_id=claim_operation_id,
            manage_execution=manage_execution,
            expected_provider_revision=claim_expected_provider_revision,
            expected_registry_sha256=claim_expected_registry_sha256,
            routing_registry_witness=routing_registry_witness,
            task_lease_idempotency_key=task_lease_idempotency_key,
            task_lease_expected_version=task_lease_expected_version,
            require_lease_idempotency_key=require_lease_idempotency_key,
            require_lease_expected_version=require_lease_expected_version,
            ttl_seconds=ttl_seconds,
            project=project,
            state_file=state_file,
        )
    # Translate the compatibility-sized CLI signature exactly once.  The
    # canonical transaction now owns ordinary role/binding/work-declaration
    # edits as well as text/note corrections. User completion is dispatched to
    # the terminal owner; Monitor observations retain their dedicated route.
    planning_intent = build_canonical_update_intent(
        status=status, evidence=evidence, reason=reason, task_class=task_class,
        action_kind=action_kind, task_domain=task_domain,
        task_repository=task_repository, continuation_policy=continuation_policy,
        required_write_scopes=required_write_scopes,
        required_capabilities=required_capabilities,
        target_capabilities=target_capabilities,
        explore_result_node_refs=explore_result_node_refs,
        append_explore_result_node_refs=append_explore_result_node_refs,
        decision_scope=decision_scope,
        required_decision_scopes=required_decision_scopes,
        supervise_recommendation=supervise_recommendation,
        claimed_by=claimed_by, bound_agent=bound_agent, goal_bound=goal_bound,
        blocks_agent=blocks_agent, clear_blocks_agent=clear_blocks_agent,
        excluded_agents=excluded_agents,
        clear_excluded_agents=clear_excluded_agents,
        global_gate=global_gate, clear_global_gate=clear_global_gate,
        unblocks_todo_id=unblocks_todo_id,
        successor_todo_ids=successor_todo_ids, resume_when=resume_when,
        clear_resume_when=clear_resume_when, no_followup=no_followup,
        clear_claim=clear_claim,
    )
    if priority is not None:
        planning_intent["priority"] = priority
    if clear_priority:
        planning_intent["clear_priority"] = True
    monitor_observation = (
        monitor_metadata if isinstance(monitor_metadata, MonitorPollObservation) else None
    )
    # The provider selects the authority and owns edit validity. The typed
    # decoder also rejects empty or invalid edits without consulting Markdown.
    if not claim_only:
        return update_canonical_todo_if_promoted(
            registry_path=registry_path, runtime_root=shadow_runtime_root,
            goal_id=goal_id, todo_id=normalize_todo_id(todo_id) or todo_id,
            actor_agent_id=agent_id, role=role, text=text, note=note, dry_run=dry_run,
            project=project, state_file=state_file,
            operation_id=update_operation_id,
            claim_operation_id=claim_operation_id,
            authority_reason=authority_reason,
            expected_provider_revision=update_expected_provider_revision,
            expected_registry_sha256=update_expected_registry_sha256,
            routing_registry_witness=routing_registry_witness,
            task_lease_idempotency_key=task_lease_idempotency_key,
            task_lease_expected_version=task_lease_expected_version,
            monitor_observation=monitor_observation,
            completion_validation_revision=validation_revision_declaration,
            require_active_goal=require_active_goal,
            planning_intent={**planning_intent, **(
                {"monitor_metadata": monitor_metadata}
                if monitor_metadata and monitor_observation is None
                else {}
            )},
        )


def complete_goal_todo(
    *,
    registry_path: Path,
    goal_id: str,
    runtime_root_arg: str | None = None,
    todo_id: str,
    role: str | None = None,
    decision_outcome: str | None = None,
    evidence: str | None = None,
    completion_result_file: Path | None = None,
    completion_turn_key: str | None = None,
    completion_identity_source: str | None = None,
    terminal_review_basis: Mapping[str, Any] | None = None,
    routing_registry_witness: dict[str, str] | None = None,
    expected_todo_text_sha256: str | None = None,
    require_captured_todo_text: bool = False,
    completion_delivery_workspace: Mapping[str, Any] | None = None,
    completion_validation_workspace_path: Path | None = None,
    task_lease_idempotency_key: str | None = None,
    task_lease_expected_version: int | None = None,
    claim_operation_id: str | None = None,
    note: str | None = None,
    no_followup: bool = False,
    successor_todo_ids: list[str] | None = None,
    claimed_by: str | None = None,
    clear_claim: bool = False,
    next_agent_todo: str | None = None,
    next_user_todo: str | None = None,
    next_user_task_class: str | None = None,
    next_claimed_by: str | None = None,
    next_task_class: str | None = None,
    next_action_kind: str | None = None,
    next_task_repository: str | None = None,
    next_required_capabilities: list[str] | None = None,
    next_continuation_policy: str | None = None,
    next_excluded_agents: list[str] | None = None,
    self_merged: bool = False,
    agent_id: str | None = None, authority_reason: str | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    return route_terminal_call("complete", locals())


def supersede_goal_todo(
    *,
    registry_path: Path,
    goal_id: str,
    runtime_root_arg: str | None = None,
    todo_id: str,
    role: str | None = None,
    reason: str | None = None,
    successor_todo_ids: list[str] | None = None,
    next_agent_todo: str | None = None,
    next_user_todo: str | None = None,
    next_user_task_class: str | None = None,
    next_claimed_by: str | None = None,
    next_task_class: str | None = None,
    next_action_kind: str | None = None,
    next_task_repository: str | None = None,
    next_required_capabilities: list[str] | None = None,
    next_continuation_policy: str | None = None,
    next_excluded_agents: list[str] | None = None,
    agent_id: str | None = None,
    authority_reason: str | None = None,
    completion_turn_key: str | None = None,
    terminal_review_basis: Mapping[str, Any] | None = None,
    routing_registry_witness: dict[str, str] | None = None,
    task_lease_idempotency_key: str | None = None,
    task_lease_expected_version: int | None = None,
    claim_operation_id: str | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    return route_terminal_call("supersede", locals())


def archive_completed_todos(
    *,
    registry_path: Path,
    goal_id: str,
    runtime_root_arg: str | None = None,
    role: str = "agent",
    max_active_done: int = ARCHIVE_COMPLETED_DEFAULT_MAX_ACTIVE_DONE,
    todo_id: str | None = None,
    operation_id: str | None = None,
    expected_provider_revision: str | None = None,
    expected_registry_sha256: str | None = None,
    routing_registry_witness: dict[str, str] | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    return route_terminal_call("archive", locals())

"""Reviewed and legacy Todo, Monitor, and Gate update execution helpers."""

from __future__ import annotations

from collections.abc import Mapping

from ..control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
    read_canonical_todos_if_promoted,
)
from ..control_plane.todos.completion_validation import COMPLETION_VALIDATION_IN_PROGRESS
from ..control_plane.todos.contract import normalize_todo_id
from ..control_plane.todos.list_readback import list_goal_todos
from ..control_plane.todos.mutation_api import (
    archive_completed_todos,
    complete_goal_todo,
    supersede_goal_todo,
    update_goal_todo,
)
from ..control_plane.todos.provider_projection import projection_delivery_requires_ack
from ..control_plane.collaboration.action_store_common import (
    ActionConflictError,
    _canonical_digest,
    _opaque_id,
    is_str_dict,
    require_str_dict,
)
from .todo_action_contracts import (
    CANONICAL_TERMINAL_BASIS_SCHEMA_VERSION,
    CANONICAL_UPDATE_BASIS_SCHEMA_VERSION,
    MONITOR_OUTCOME_BY_OPERATION,
    ChatTodoActionHost,
    TodoActionServiceSelf,
    TodoUpdateRunner,
    as_dict_list,
    as_optional_int,
    as_optional_str,
    as_optional_str_list,
    decision_readback,
    parse_reviewed_terminal_options,
    parse_reviewed_update_options,
)
from .todo_source import ChatTodoSource, ChatTodoSourceChanged, resolve_chat_todo_source


def _maybe_claim_for_reassign(
    source: ChatTodoSource,
    *,
    goal_id: str,
    todo_id: str,
    agent_id: str | None,
    role: str | None,
    dry_run: bool,
    claim_op: str | None,
    claim_rev: str | None,
    claim_sha: str | None,
) -> dict[str, object] | None:
    """Route initial/same-owner reassigns through canonical Todo claim so hard_lease Goals acquire a lease."""
    snapshot = read_canonical_todos_if_promoted(
        runtime_root=source.runtime_root,
        goal_id=goal_id,
    )
    canonical_todo_id = normalize_todo_id(todo_id) or todo_id
    target_todo = (
        next(
            (
                row
                for row in (snapshot.get("todos") or [])
                if isinstance(row, Mapping) and row.get("todo_id") in {todo_id, canonical_todo_id}
            ),
            None,
        )
        if isinstance(snapshot, Mapping)
        else None
    )
    current_claimed_by = (
        as_optional_str(target_todo.get("claimed_by"))
        if isinstance(target_todo, Mapping)
        else None
    )
    current_status = (
        as_optional_str(target_todo.get("status"))
        if isinstance(target_todo, Mapping)
        else None
    )
    handoff_mode = (
        as_optional_str(snapshot.get("handoff_mode"))
        if isinstance(snapshot, Mapping)
        else None
    )
    if snapshot is not None and not (
        isinstance(target_todo, Mapping)
        and current_claimed_by in {None, agent_id}
        and (current_status == "open" or handoff_mode == "hard_lease")
    ):
        return None
    return update_goal_todo(
        registry_path=source.registry_path,
        runtime_root_arg=str(source.runtime_root),
        routing_registry_witness=source.routing_registry_witness,
        goal_id=goal_id,
        todo_id=todo_id,
        claimed_by=agent_id,
        agent_id=agent_id,
        role=role,
        claim_only=True,
        manage_execution=True,
        dry_run=dry_run,
        claim_operation_id=claim_op,
        claim_expected_provider_revision=claim_rev,
        claim_expected_registry_sha256=claim_sha,
    )


_REASSIGN_EDIT_FIELDS = (
    "text",
    "status",
    "note",
    "resume_when",
    "successor_todo_ids",
    "clear_priority",
)


def _dispatch_todo_update_mutation(
    source: ChatTodoSource,
    parameters: Mapping[str, object],
    *,
    goal_id: str,
    operation: str,
    basis: Mapping[str, object] | None,
    operation_id: str | None,
    dry_run: bool,
    agent_id: str | None,
    note: str | None,
    successors: list[str] | None,
    lease_key: str | None,
    lease_version: int | None,
) -> dict[str, object]:
    status = as_optional_str(parameters.get("status"))
    if operation == "complete":
        status = "done"
    elif operation == "block":
        status = "blocked"
    elif operation == "defer":
        status = "deferred"
    todo_id = str(parameters["todo_id"])
    update_op, update_rev, update_sha = parse_reviewed_update_options(basis, operation_id)
    has_accompanying_edits = (
        "priority" in parameters
        or any(bool(parameters.get(field)) for field in _REASSIGN_EDIT_FIELDS)
    )
    if operation == "reassign" and not has_accompanying_edits:
        claimed = _maybe_claim_for_reassign(
            source,
            goal_id=goal_id,
            todo_id=todo_id,
            agent_id=agent_id,
            role=as_optional_str(parameters.get("role")),
            dry_run=dry_run,
            claim_op=update_op,
            claim_rev=update_rev,
            claim_sha=update_sha,
        )
        if claimed is not None:
            return claimed
    reason = (
        (note or "Owner requested deferral")
        if operation in {"block", "defer"}
        else ((note or "Owner explicitly requested task resumption") if status == "open" else None)
    )
    return update_goal_todo(
        registry_path=source.registry_path,
        runtime_root_arg=str(source.runtime_root),
        routing_registry_witness=source.routing_registry_witness,
        goal_id=goal_id,
        todo_id=todo_id,
        text=as_optional_str(parameters.get("text")),
        priority=as_optional_str(parameters.get("priority")),
        clear_priority=bool(
            parameters.get("clear_priority", False) or ("priority" in parameters and parameters["priority"] is None)
        ),
        status=status,
        role="user" if operation == "complete" else None,
        no_followup=bool(parameters.get("no_followup", True)) if operation == "complete" else None,
        # The established block control uses note as its pause reason;
        # preserve the task's existing notes. Explicit ordinary note edits
        # and lifecycle effects still share the canonical transaction.
        note=(note if operation != "block" or basis is None else None),
        reason=reason,
        claimed_by=(agent_id if operation == "reassign" else None),
        resume_when=as_optional_str(parameters.get("resume_when")),
        clear_resume_when=(
            (operation == "block" or (status == "open" and not parameters.get("resume_when")))
            and basis is not None
        ),
        successor_todo_ids=successors,
        agent_id=agent_id,
        authority_reason="owner-confirmed typed Chat action",
        dry_run=dry_run,
        task_lease_idempotency_key=lease_key,
        task_lease_expected_version=lease_version,
        update_operation_id=update_op,
        update_expected_provider_revision=update_rev,
        update_expected_registry_sha256=update_sha,
    )


def _archive_todo_update(
    source: ChatTodoSource,
    parameters: Mapping[str, object],
    *,
    goal_id: str,
    dry_run: bool,
    basis: Mapping[str, object] | None,
    operation_id: str | None,
) -> dict[str, object]:
    todo_id = str(parameters["todo_id"])
    todo_role = as_optional_str(parameters.get("role"))
    if todo_role is None:
        listed = list_goal_todos(
            **source.writer_scope(), goal_id=goal_id, role="agent", todo_id=todo_id,
        )
        if listed.get("todo") is None and not listed.get("ambiguous"):
            listed = list_goal_todos(
                **source.writer_scope(), goal_id=goal_id, role="user", todo_id=todo_id,
            )
        item = listed.get("todo")
        if item is None:
            raise ValueError("The Task is no longer available in this Goal.")
        todo_role = str(item.get("role") or "agent")
    archive_op, archive_rev, archive_sha = parse_reviewed_update_options(basis, operation_id)
    try:
        archived = archive_completed_todos(
            registry_path=source.registry_path,
            runtime_root_arg=str(source.runtime_root),
            routing_registry_witness=source.routing_registry_witness,
            goal_id=goal_id,
            role=todo_role,
            todo_id=todo_id,
            max_active_done=0,
            operation_id=archive_op,
            expected_provider_revision=archive_rev,
            expected_registry_sha256=archive_sha,
            dry_run=dry_run,
        )
    except LocalCoordinationAuthorityUnavailable as exc:
        if exc.code in {"todo_not_found", "todo_not_completed", "standing_decision_retained"}:
            raise ValueError(str(exc)) from exc
        raise
    return {
        **archived,
        "ok": bool(archived.get("ok", True)),
        "todo_id": todo_id,
        "changed": bool(archived.get("moved_count", 0) > 0),
    }


def run_todo_update(
    host: ChatTodoActionHost,
    parameters: Mapping[str, object],
    *,
    dry_run: bool,
    basis: Mapping[str, object] | None = None,
    operation_id: str | None = None,
) -> dict[str, object]:
    """Validate and execute canonical Todo mutations (edit or terminal complete)."""
    goal_id = str(parameters["goal_id"])
    operation = str(parameters.get("operation") or "edit")
    reviewed = parameters.get("review_basis")
    if dry_run and isinstance(reviewed, Mapping) and (
        basis is None or any(basis.get(key) != value for key, value in reviewed.items())
    ):
        raise ValueError("The Task source changed. Reload its complete requirements before saving.")
    source = resolve_chat_todo_source(host, goal_id)
    if basis is not None:
        source.require_review(dict(basis))
    # Transport only caller-supplied proof. The terminal owner revalidates
    # the execution; a lease read or a Todo claim is never substitute proof.
    lease_key = (
        as_optional_str(parameters.get("task_lease_idempotency_key"))
        if operation == "complete" and "task_lease_idempotency_key" in parameters
        else None
    )
    lease_version = (
        as_optional_int(parameters.get("task_lease_expected_version"), field="task_lease_expected_version")
        if operation == "complete" and "task_lease_expected_version" in parameters
        else None
    )
    successors = as_optional_str_list(parameters.get("successor_todo_ids"), field="successor_todo_ids")
    agent_id = as_optional_str(parameters.get("agent_id"))
    note = as_optional_str(parameters.get("note"))
    if operation == "archive":
        return _archive_todo_update(
            source,
            parameters,
            goal_id=goal_id,
            dry_run=dry_run,
            basis=basis,
            operation_id=operation_id,
        )
    if operation == "complete" and (
        basis is None or basis.get("schema_version") == CANONICAL_TERMINAL_BASIS_SCHEMA_VERSION
    ):
        completion_turn_key, terminal_review_basis = parse_reviewed_terminal_options(basis, operation_id)
        evidence = as_optional_str(parameters.get("evidence")) or note
        return complete_goal_todo(
            registry_path=source.registry_path,
            runtime_root_arg=str(source.runtime_root),
            routing_registry_witness=source.routing_registry_witness,
            goal_id=goal_id,
            todo_id=str(parameters["todo_id"]),
            note=note,
            evidence=evidence,
            no_followup=bool(parameters.get("no_followup", True)),
            successor_todo_ids=successors,
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            dry_run=dry_run,
            task_lease_idempotency_key=lease_key,
            task_lease_expected_version=lease_version,
            completion_turn_key=completion_turn_key,
            terminal_review_basis=terminal_review_basis,
        )
    if operation == "supersede" and (
        basis is None or basis.get("schema_version") == CANONICAL_TERMINAL_BASIS_SCHEMA_VERSION
    ):
        completion_turn_key, terminal_review_basis = parse_reviewed_terminal_options(basis, operation_id)
        return supersede_goal_todo(
            registry_path=source.registry_path,
            runtime_root_arg=str(source.runtime_root),
            routing_registry_witness=source.routing_registry_witness,
            goal_id=goal_id,
            todo_id=str(parameters["todo_id"]),
            reason=note or "Superseded via owner-confirmed typed Chat action",
            successor_todo_ids=successors,
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            completion_turn_key=completion_turn_key,
            terminal_review_basis=terminal_review_basis,
            dry_run=dry_run,
        )
    return _dispatch_todo_update_mutation(
        source, parameters, goal_id=goal_id, operation=operation, basis=basis,
        operation_id=operation_id, dry_run=dry_run, agent_id=agent_id, note=note,
        successors=successors, lease_key=lease_key, lease_version=lease_version,
    )


def run_gate_resolve(
    host: ChatTodoActionHost,
    parameters: Mapping[str, object],
    *,
    dry_run: bool,
    basis: Mapping[str, object] | None = None,
    operation_id: str | None = None,
) -> dict[str, object]:
    """Validate and record a User gate resolution via the terminal owner."""
    goal_id = str(parameters["goal_id"])
    source = resolve_chat_todo_source(host, goal_id)
    if basis is not None:
        source.require_review(dict(basis))
    completion_turn_key, terminal_review_basis = parse_reviewed_terminal_options(basis, operation_id)
    return complete_goal_todo(
        registry_path=source.registry_path,
        runtime_root_arg=str(source.runtime_root),
        routing_registry_witness=source.routing_registry_witness,
        goal_id=goal_id,
        todo_id=str(parameters["todo_id"]),
        role="user",
        decision_outcome=str(parameters["decision"]),
        evidence=as_optional_str(parameters.get("note")),
        no_followup=True,
        agent_id=as_optional_str(parameters.get("agent_id")),
        authority_reason="owner-confirmed typed Chat decision",
        dry_run=dry_run,
        completion_turn_key=completion_turn_key,
        terminal_review_basis=terminal_review_basis,
    )


def canonical_update_basis(
    host: ChatTodoActionHost,
    goal_id: str,
    *,
    completion_todo_id: str | None = None,
    decision: bool = False,
) -> dict[str, object] | None:
    """Snapshot canonical authority identity and revision with TOCTOU verification."""
    source = resolve_chat_todo_source(host, goal_id)
    authority = read_canonical_todos_if_promoted(runtime_root=source.runtime_root, goal_id=goal_id)
    current = resolve_chat_todo_source(host, goal_id)
    if (current.source_identity, current.registry_sha256) != (source.source_identity, source.registry_sha256):
        raise ValueError("Todo authority registration changed while reading; retry")
    if authority is None:
        return None
    terminal = decision or (
        completion_todo_id is not None
        and not any(
            todo.get("todo_id") == completion_todo_id and todo.get("role") == "user"
            for todo in as_dict_list(authority.get("todos"))
        )
    )
    return {
        "schema_version": (
            CANONICAL_TERMINAL_BASIS_SCHEMA_VERSION if terminal else CANONICAL_UPDATE_BASIS_SCHEMA_VERSION
        ),
        "provider_revision": authority["provider_revision"],
        "source_authority": authority["source_authority"],
        "registry_sha256": source.registry_sha256,
        "source_identity": source.source_identity,
    }


def _handle_reviewed_edit_error(
    host: ChatTodoActionHost,
    proposal_id: str,
    proposal: Mapping[str, object],
    operation_id: str,
    error: LocalCoordinationAuthorityUnavailable,
    *,
    terminal: bool,
) -> dict[str, object]:
    if error.code == COMPLETION_VALIDATION_IN_PROGRESS:
        raise ActionConflictError(str(error)) from error
    if (
        terminal
        and error.code == "authority_source_changed"
        and error.payload.get("completion_validation_executed") is True
    ):
        host.store.mark_failed(
            proposal_id,
            error_code="canonical_update_validation_source_changed",
            message="Todo authority registration changed during completion validation; retry",
            details={"operation_id": operation_id, "reason_code": error.code},
        )
        raise ValueError("Todo authority registration changed during completion validation; retry") from error
    if error.code in {"provider_revision_mismatch", "authority_source_changed", "provider_revision_conflict"}:
        stale = host.store.apply(
            proposal_id,
            current_state_fingerprint=_canonical_digest(
                {"expected": proposal["expected_state_fingerprint"], "conflict": error.code}
            ),
            receipt={},
        )
        return {"proposal": stale, "turn": None}
    failed = host.store.mark_failed(
        proposal_id,
        error_code="canonical_update_retry_required",
        message="The edit is not yet verified. Retry this proposal to recover the original operation.",
        details={"operation_id": operation_id, "reason_code": error.code},
    )
    return {"proposal": failed, "turn": None}


def _reviewed_edit_outcome(action_kind: str, operation: str, *, changed: bool) -> str:
    if action_kind == "gate.resolve":
        return "gate_resolved"
    if action_kind == "monitor.update":
        return MONITOR_OUTCOME_BY_OPERATION[operation]
    if operation == "complete":
        return "todo_completed"
    if operation == "supersede":
        return "todo_superseded"
    if operation == "archive":
        return "todo_archived"
    return "todo_updated" if changed else "todo_unchanged"


def _finalize_reviewed_edit(
    host: TodoActionServiceSelf,
    proposal_id: str,
    proposal: Mapping[str, object],
    parameters: Mapping[str, object],
    *,
    action_kind: str,
    operation_id: str,
    todo_id: str,
    original: Mapping[str, object],
    result: Mapping[str, object],
) -> dict[str, object]:
    signal_scope_status = result.get("signal_scope_status")
    if signal_scope_status == "unverified":
        failed = host.store.mark_failed(
            proposal_id,
            error_code="monitor_signal_scope_unverified",
            message=(
                "The monitor edit was committed, but its signal scope could not be verified. "
                "Retry this proposal to apply or read back the current signal scope."
            ),
            details={
                "operation_id": operation_id,
                "todo_id": todo_id,
                "canonical_committed": True,
                "signal_scope_status": "unverified",
            },
        )
        return {"proposal": failed, "turn": None}
    operation = str(parameters.get("operation", "edit"))
    receipt: dict[str, object] = {
        "receipt_id": _canonical_digest({"proposal_id": proposal_id, "todo_id": todo_id})[:32],
        "outcome": _reviewed_edit_outcome(action_kind, operation, changed=bool(original.get("changed"))),
        "projection_verified": True,
        "projection_delivery": result["projection_delivery"],
        "operation_id": operation_id,
        "canonical_status": result.get("provider_status", result.get("status")),
        "resource_ids": {"goal_id": str(parameters["goal_id"]), "todo_id": todo_id},
    }
    if isinstance(signal_scope_status, str) and signal_scope_status:
        receipt["signal_scope_status"] = signal_scope_status
        current_signal_scope = result.get("current_signal_scope")
        if isinstance(current_signal_scope, Mapping):
            receipt["current_signal_scope"] = dict(current_signal_scope)
    if action_kind == "gate.resolve":
        receipt.update(decision_readback(result))
    stored = host.store.apply(
        proposal_id,
        current_state_fingerprint=str(proposal["expected_state_fingerprint"]),
        receipt=receipt,
    )
    return {"proposal": stored, "turn": None}


def apply_reviewed_todo_edit(
    host: TodoActionServiceSelf,
    proposal_id: str,
    proposal: Mapping[str, object],
    parameters: dict[str, object],
) -> dict[str, object]:
    """Recover or execute a canonical update bound to a reviewed basis."""
    operation_id = f"chat-update:{proposal_id}"
    raw_basis = proposal.get("canonical_update_basis")
    basis = (
        require_str_dict(raw_basis, error="canonical update review basis is malformed")
        if raw_basis is not None
        else None
    )
    action_kind = str(proposal["action_kind"])
    run: TodoUpdateRunner = (
        host._run_monitor_update
        if action_kind == "monitor.update"
        else host._run_gate_resolve
        if action_kind == "gate.resolve"
        else host._run_todo_update
    )
    terminal = action_kind == "gate.resolve" or parameters.get("operation") in {"complete", "supersede", "stop"}
    try:
        result = run(parameters, dry_run=False, basis=basis, operation_id=operation_id)
    except ChatTodoSourceChanged as error:
        failed = host.store.mark_failed(
            proposal_id, error_code="canonical_update_source_changed", message=str(error),
            details={"operation_id": operation_id},
        )
        return {"proposal": failed, "turn": None}
    except LocalCoordinationAuthorityUnavailable as error:
        return _handle_reviewed_edit_error(host, proposal_id, proposal, operation_id, error, terminal=terminal)
    if result.get("ok") is not True:
        failed = host.store.mark_failed(
            proposal_id,
            error_code="canonical_update_validation_failed",
            message=(
                "Completion validation did not pass. "
                "The Todo was not completed; retry after resolving the validation failure."
            ),
            details={"operation_id": operation_id, "reason_code": result.get("reason_code")},
        )
        return {"proposal": failed, "turn": None}
    raw_original = result.get("original_receipt")
    nested_original = raw_original.get("result") if is_str_dict(raw_original) else None
    original: Mapping[str, object] = (
        nested_original
        if is_str_dict(nested_original) and "changed" in nested_original
        else (raw_original if is_str_dict(raw_original) and "changed" in raw_original else result)
    )
    todo_id = _opaque_id(result.get("todo_id"), field="todo_id")
    host.store.save_checkpoint(
        proposal_id,
        step="canonical_update",
        receipt={"operation_id": operation_id, "todo_id": todo_id, "changed": original.get("changed") is True},
    )
    if not projection_delivery_requires_ack(result.get("projection_delivery")):
        failed = host.store.mark_failed(
            proposal_id,
            error_code="canonical_update_projection_pending",
            message=(
                "The edit was committed. Display delivery is pending; "
                "retry this proposal to restore the current view."
            ),
            details={"operation_id": operation_id, "canonical_committed": True},
        )
        return {"proposal": failed, "turn": None}
    return _finalize_reviewed_edit(
        host,
        proposal_id,
        proposal,
        parameters,
        action_kind=action_kind,
        operation_id=operation_id,
        todo_id=todo_id,
        original=original,
        result=result,
    )


def apply_todo_update(
    host: TodoActionServiceSelf,
    proposal_id: str,
    proposal: Mapping[str, object],
    parameters: dict[str, object],
) -> dict[str, object]:
    """Execute either a canonical-basis-reviewed update or legacy fingerprint update."""
    if proposal.get("canonical_update_basis") is not None:
        return host._apply_reviewed_todo_edit(proposal_id, proposal, parameters)
    goal_id = str(parameters["goal_id"])
    current_fingerprint = host._goal_state_fingerprint(goal_id)
    if current_fingerprint != proposal.get("expected_state_fingerprint"):
        stale = host.store.apply(proposal_id, current_state_fingerprint=current_fingerprint, receipt={})
        return {"proposal": stale, "turn": None}
    operation = str(parameters.get("operation") or "edit")
    decision = proposal.get("action_kind") == "gate.resolve"
    result = (host._run_gate_resolve if decision else host._run_todo_update)(parameters, dry_run=False)
    todo_id = _opaque_id(result.get("todo_id"), field="todo_id")
    receipt: dict[str, object] = {
        "receipt_id": _canonical_digest({"proposal_id": proposal_id, "todo_id": todo_id})[:32],
        "outcome": (
            "gate_resolved"
            if decision
            else "todo_completed"
            if operation == "complete"
            else "todo_superseded"
            if operation == "supersede"
            else "todo_archived"
            if operation == "archive"
            else ("todo_updated" if result.get("changed") else "todo_unchanged")
        ),
        "projection_verified": True,
        "resource_ids": {"goal_id": goal_id, "todo_id": todo_id},
    }
    if decision:
        receipt.update(decision_readback(result))
    stored = host.store.apply(proposal_id, current_state_fingerprint=current_fingerprint, receipt=receipt)
    return {"proposal": stored, "turn": None}


__all__ = [
    "apply_reviewed_todo_edit",
    "apply_todo_update",
    "canonical_update_basis",
    "run_gate_resolve",
    "run_todo_update",
]

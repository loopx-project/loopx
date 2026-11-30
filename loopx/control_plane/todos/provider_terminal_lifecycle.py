"""Provider-first complete, supersede, and archive adapters.

Python projects registry facts, serializes caller intent, executes a typed
validation effect, and drains the committed Markdown projection outbox.  The
TypeScript transaction is the sole owner of lifecycle admission and writes.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from ...state_refresh import now_local
from ..coordination.local_authority import (
    LOCAL_AUTHORITY_SOURCES,
    LocalCoordinationAuthorityRejection,
    LocalCoordinationAuthorityUnavailable,
    ambiguous_todo_write,
    claim_worktree_candidate,
    read_canonical_todos_if_promoted,
    require_canonical_authority,
    raise_canonical_write_failure,
)
from ...paths import effective_runtime_root
from ..effect_runtime import (
    CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
    EffectRuntimeResponseAmbiguous,
    effect_runtime_request_scope,
    effect_runtime_result,
)
from .completion_policy import build_completion_policy_request
from .completion_transaction import require_completion_successor_todo_ids
from .completion_validation import (
    completion_validation_execution,
    completion_validation_failure,
    execute_completion_validation_effects,
    resolve_private_completion_validation_declaration,
)
from .contract import resolve_next_user_task_class
from .mutation_authority import todo_lifecycle_facts
from ..coordination.authority_source_capture import authority_registry_source
from .path_resolution import resolve_todo_state_path
from .provider_projection import projection_delivery_requires_ack, settle_canonical_todo_projection
from .successor_derivation import build_successor_intents
from .completion_result import read_completion_result, store_completion_result

_TERMINAL_REQUEST_SCHEMA = "loopx_local_coordination_todo_terminal_lifecycle_request_v3"
_ARCHIVE_REQUEST_SCHEMA = "loopx_local_coordination_todo_archive_request_v0"
_ARCHIVE_ACK_REQUEST_SCHEMA = "loopx_local_coordination_todo_archive_ack_request_v0"
_ACCEPTED = {"applied", "recovered", "replayed", "no_change", "planned"}


def _non_negative_integer(value: Any, label: str, *, optional: bool) -> int | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        suffix = " or None" if optional else ""
        raise ValueError(f"{label} must be a non-negative integer{suffix}")
    result: int = value
    return result


def route_terminal_call(command: str, call: Mapping[str, Any]) -> dict[str, Any]:
    registry_path = Path(call["registry_path"])
    goal_id = str(call["goal_id"])
    runtime_root = effective_runtime_root(registry_path, call.get("runtime_root_arg"))
    if command == "archive":
        role = str(call["role"])
        max_active_done = _non_negative_integer(
            call["max_active_done"], "max_active_done", optional=False
        )
        assert max_active_done is not None
        if role not in {"user", "agent"}:
            raise ValueError("todo role must be one of: user, agent")
        project, state_file = resolve_todo_state_path(
            registry_path=registry_path,
            goal_id=goal_id,
            project=call.get("project"),
            state_file=call.get("state_file"),
            # Canonical archive can recover its display after committing or
            # replaying, so a missing projection file is not admission.
            require_existing=False,
        )
        result = archive_canonical_todos_if_promoted(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            role=role,
            max_active_done=max_active_done,
            dry_run=bool(call["dry_run"]),
            project=project,
            state_file=state_file,
        )
        if result is None:
            require_canonical_authority(goal_id=goal_id, operation="todo_archive")
        return result

    next_agent_todo = call.get("next_agent_todo")
    if call.get("next_task_repository") and not next_agent_todo:
        raise ValueError("--next-task-repository requires --next-agent-todo")
    if call.get("next_required_capabilities") and not next_agent_todo:
        raise ValueError("--next-required-capability requires --next-agent-todo")
    project, state_file = resolve_todo_state_path(
        registry_path=registry_path,
        goal_id=goal_id,
        project=call.get("project"),
        state_file=call.get("state_file"),
        # Completion consumes canonical state and can rebuild its display just
        # like archive. The legacy caller below still requires its source file.
        require_existing=False,
    )
    complete = command == "complete"
    result = terminal_canonical_todo_if_promoted(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        command=command,
        todo_id=str(call["todo_id"]),
        role=call.get("role"),
        actor_agent_id=call.get("agent_id"),
        authority_reason=call.get("authority_reason"),
        decision_outcome=call.get("decision_outcome") if complete else None,
        evidence=call.get("evidence") if complete else None,
        completion_result_file=call.get("completion_result_file") if complete else None,
        note=call.get("note") if complete else "superseded",
        reason=None if complete else call.get("reason"),
        completion_turn_key=call.get("completion_turn_key") if complete else None,
        completion_identity_source=(
            call.get("completion_identity_source") if complete else None
        ),
        review_basis=call.get("terminal_review_basis"),
        routing_registry_witness=call.get("routing_registry_witness"),
        expected_todo_text_sha256=call.get("expected_todo_text_sha256"),
        require_captured_todo_text=call.get("require_captured_todo_text") is True,
        completion_delivery_workspace=(
            call.get("completion_delivery_workspace") if complete else None
        ),
        completion_validation_workspace_path=(
            call.get("completion_validation_workspace_path") if complete else None
        ),
        claim_operation_id=call.get("claim_operation_id"),
        task_lease_idempotency_key=call.get("task_lease_idempotency_key"),
        task_lease_expected_version=_non_negative_integer(
            call.get("task_lease_expected_version"),
            "task_lease_expected_version",
            optional=True,
        ),
        no_followup=bool(call.get("no_followup")) if complete else False,
        successor_todo_ids=require_completion_successor_todo_ids(call.get("successor_todo_ids")),
        claimed_by=call.get("claimed_by") if complete else None,
        clear_claim=bool(call.get("clear_claim")) if complete else False,
        next_agent_todo=next_agent_todo,
        next_user_todo=call.get("next_user_todo"),
        next_user_task_class=resolve_next_user_task_class(
            call.get("next_user_todo"), call.get("next_user_task_class")
        ),
        next_claimed_by=call.get("next_claimed_by"),
        next_task_class=call.get("next_task_class"),
        next_action_kind=call.get("next_action_kind"),
        next_task_repository=call.get("next_task_repository"),
        next_required_capabilities=call.get("next_required_capabilities"),
        next_continuation_policy=call.get("next_continuation_policy"),
        next_excluded_agents=call.get("next_excluded_agents"),
        self_merged=bool(call.get("self_merged")) if complete else False,
        dry_run=bool(call["dry_run"]),
        project=project,
        state_file=state_file,
    )
    if result is None:
        require_canonical_authority(goal_id=goal_id, operation="todo_terminal")
    return result


def _todo_by_id(
    todos: Iterable[Mapping[str, Any]], todo_id: str
) -> dict[str, Any] | None:
    return next(
        (dict(todo) for todo in todos if str(todo.get("todo_id") or "") == todo_id),
        None,
    )


def _projection_payload(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise LocalCoordinationAuthorityUnavailable(
            "canonical Todo projection returned an invalid result",
            code="local_authority_todo_projection_invalid_result",
            payload={"source_authority": "file_v0"},
        )
    return dict(value)


def _terminal_operation_id(
    *,
    command: str,
    goal_id: str,
    todo_id: str,
    completion_turn_key: str | None,
) -> str:
    """Name one logical terminal operation independently of retry prose."""

    operation_identity = completion_turn_key or "unscoped"
    digest = hashlib.sha256(
        (
            "loopx-provider-terminal-operation-v0\0"
            f"{command}\0{goal_id}\0{todo_id}\0{operation_identity}"
        ).encode("utf-8")
    ).hexdigest()
    return f"todo-terminal:{digest[:32]}"


def _archive_operation_id(
    *,
    goal_id: str,
    role: str,
    max_active_done: int,
    provider_revision: str,
) -> str:
    """Bind one archive attempt to the canonical snapshot it selected from."""

    digest = hashlib.sha256(
        f"{goal_id}\0{role}\0{max_active_done}\0{provider_revision}".encode("utf-8")
    ).hexdigest()
    return f"todo-archive:{digest[:32]}"


def _persist_validated_completion_result(
    *,
    request: Mapping[str, Any],
    source: Path,
    runtime_root: Path,
    goal_id: str,
    expected_descriptor: Mapping[str, Any] | None,
) -> None:
    """Persist host-local bytes only after the owner's validation effects pass."""
    receipts = request.get("goal_acceptance_validation_receipts")
    passed = (isinstance(receipts, list) and bool(receipts) and
              all(isinstance(row, Mapping) and isinstance(row.get("receipt"), Mapping) and
                  row["receipt"].get("passed") is True for row in receipts))
    caller_receipt = request.get("validation_receipt")
    if passed and (caller_receipt is None or
                   isinstance(caller_receipt, Mapping) and caller_receipt.get("passed") is True):
        staged = store_completion_result(source=source, runtime_root=runtime_root, goal_id=goal_id)
        if staged != expected_descriptor:
            raise ValueError("completion result changed during acceptance validation")


def _dispatch_terminal_with_validation(
    request: dict[str, Any],
    *,
    registry_path: Path,
    runtime_root: Path,
    state_file: Path | None,
    target: Mapping[str, Any],
    delivery_workspace: Mapping[str, Any] | None,
    validation_workspace_path: Path | None,
    completion_result_file: Path | None,
    result_descriptor: Mapping[str, Any] | None,
) -> tuple[Any, bool]:
    goal_id, todo_id = request["goal_id"], request["todo_id"]
    role, dry_run = request["role"], request["dry_run"]

    def dispatch() -> Any:
        return effect_runtime_result(
            "coordination.local_authority.todo_terminal", request,
            timeout=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
        )

    result = dispatch()
    if isinstance(result, Mapping) and result.get("status") == "resolve_validation":
        # Admission and receipt recovery precede host-local declaration IO.
        # Resolving private argv grants no authority to run it; re-enter the
        # same transaction and original source witness before executing effects.
        if state_file is None:
            raise ValueError("canonical Todo completion validation requires its private state projection")
        request["validation_source_provider_revision"] = result["provider_revision"]
        request["validation_declaration"] = resolve_private_completion_validation_declaration(
            canonical_todo=target, state_file=state_file, runtime_root=runtime_root,
            registry_path=registry_path, goal_id=goal_id, todo_id=todo_id, role=role,
            persist_if_resolved=not dry_run,
        )
        result = dispatch()
    if not isinstance(result, Mapping) or result.get("status") != "execute_validation":
        return result, False

    request["validation_source_provider_revision"] = result["provider_revision"]
    with completion_validation_execution(runtime_root=runtime_root, goal_id=goal_id, todo_id=todo_id):
        # Recheck admission and recover any original receipt while owning execution.
        request["observed_at"] = now_local()
        result = dispatch()
        if not isinstance(result, Mapping) or result.get("status") != "execute_validation":
            return result, False

        # Use the admitted identity, including any implicit Monitor cycle.
        operation_id = result.get("operation_id")
        request.update(execute_completion_validation_effects(
            result, registry_path=registry_path, goal_id=goal_id,
            delivery_workspace=delivery_workspace,
            validation_workspace_path=validation_workspace_path,
        ))
        if completion_result_file is not None and not dry_run:
            _persist_validated_completion_result(
                request=request, source=completion_result_file, runtime_root=runtime_root,
                goal_id=goal_id, expected_descriptor=result_descriptor,
            )
        request["observed_at"] = now_local()
        try:
            return dispatch(), True
        except EffectRuntimeResponseAmbiguous as error:
            if not isinstance(operation_id, str) or not operation_id:
                raise
            raise ambiguous_todo_write(
                error, registry_path=registry_path, runtime_root=request["runtime_root"],
                goal_id=goal_id, todo_id=todo_id, operation_id=operation_id,
            ) from error


def terminal_canonical_todo_if_promoted(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    command: str,
    todo_id: str,
    role: str | None,
    actor_agent_id: str | None,
    authority_reason: str | None,
    decision_outcome: str | None,
    evidence: str | None,
    completion_result_file: Path | None,
    note: str | None,
    reason: str | None,
    completion_turn_key: str | None,
    completion_identity_source: str | None,
    completion_delivery_workspace: Mapping[str, Any] | None,
    completion_validation_workspace_path: Path | None,
    claim_operation_id: str | None,
    task_lease_idempotency_key: str | None,
    task_lease_expected_version: int | None,
    no_followup: bool,
    successor_todo_ids: list[str],
    claimed_by: str | None,
    clear_claim: bool,
    next_agent_todo: str | None,
    next_user_todo: str | None,
    next_user_task_class: str | None,
    next_claimed_by: str | None,
    next_task_class: str | None,
    next_action_kind: str | None,
    next_task_repository: str | None,
    next_required_capabilities: list[str] | None,
    next_continuation_policy: str | None,
    next_excluded_agents: list[str] | None,
    self_merged: bool,
    dry_run: bool,
    review_basis: Mapping[str, Any] | None = None,
    routing_registry_witness: dict[str, str] | None = None,
    expected_todo_text_sha256: str | None = None,
    require_captured_todo_text: bool = False,
    project: Path | None = None,
    state_file: Path | None = None,
) -> dict[str, Any] | None:
    """Execute terminal canonical Todo lifecycle within a single request scope."""
    with effect_runtime_request_scope():
        return _terminal_canonical_todo_if_promoted_scoped(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            command=command,
            todo_id=todo_id,
            role=role,
            actor_agent_id=actor_agent_id,
            authority_reason=authority_reason,
            decision_outcome=decision_outcome,
            evidence=evidence,
            completion_result_file=completion_result_file,
            note=note,
            reason=reason,
            completion_turn_key=completion_turn_key,
            completion_identity_source=completion_identity_source,
            completion_delivery_workspace=completion_delivery_workspace,
            completion_validation_workspace_path=completion_validation_workspace_path,
            claim_operation_id=claim_operation_id,
            task_lease_idempotency_key=task_lease_idempotency_key,
            task_lease_expected_version=task_lease_expected_version,
            no_followup=no_followup,
            successor_todo_ids=successor_todo_ids,
            claimed_by=claimed_by,
            clear_claim=clear_claim,
            next_agent_todo=next_agent_todo,
            next_user_todo=next_user_todo,
            next_user_task_class=next_user_task_class,
            next_claimed_by=next_claimed_by,
            next_task_class=next_task_class,
            next_action_kind=next_action_kind,
            next_task_repository=next_task_repository,
            next_required_capabilities=next_required_capabilities,
            next_continuation_policy=next_continuation_policy,
            next_excluded_agents=next_excluded_agents,
            self_merged=self_merged,
            dry_run=dry_run,
            review_basis=review_basis,
            routing_registry_witness=routing_registry_witness,
            expected_todo_text_sha256=expected_todo_text_sha256,
            require_captured_todo_text=require_captured_todo_text,
            project=project,
            state_file=state_file,
        )


def _terminal_canonical_todo_if_promoted_scoped(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    command: str,
    todo_id: str,
    role: str | None,
    actor_agent_id: str | None,
    authority_reason: str | None,
    decision_outcome: str | None,
    evidence: str | None,
    completion_result_file: Path | None,
    note: str | None,
    reason: str | None,
    completion_turn_key: str | None,
    completion_identity_source: str | None,
    completion_delivery_workspace: Mapping[str, Any] | None,
    completion_validation_workspace_path: Path | None,
    claim_operation_id: str | None,
    task_lease_idempotency_key: str | None,
    task_lease_expected_version: int | None,
    no_followup: bool,
    successor_todo_ids: list[str],
    claimed_by: str | None,
    clear_claim: bool,
    next_agent_todo: str | None,
    next_user_todo: str | None,
    next_user_task_class: str | None,
    next_claimed_by: str | None,
    next_task_class: str | None,
    next_action_kind: str | None,
    next_task_repository: str | None,
    next_required_capabilities: list[str] | None,
    next_continuation_policy: str | None,
    next_excluded_agents: list[str] | None,
    self_merged: bool,
    dry_run: bool,
    review_basis: Mapping[str, Any] | None = None,
    routing_registry_witness: dict[str, str] | None = None,
    expected_todo_text_sha256: str | None = None,
    require_captured_todo_text: bool = False,
    project: Path | None = None,
    state_file: Path | None = None,
) -> dict[str, Any] | None:
    try:
        canonical = read_canonical_todos_if_promoted(
            runtime_root=runtime_root, goal_id=goal_id
        )
    except LocalCoordinationAuthorityUnavailable as exc:
        payload = dict(exc.payload)
        if exc.code == "local_authority_todo_list_unavailable" and payload.get(
            "status"
        ) == "missing":
            payload["recovery"] = {
                "action": "restore_canonical_authority",
                "runtime_root": str(runtime_root.expanduser().resolve(strict=False)),
                "goal_id": goal_id,
                "legacy_markdown_fallback_allowed": False,
                "retry_after": "canonical_provider_readback_loaded",
            }
        raise_canonical_write_failure(
            {**payload, "error_code": exc.code}, goal_id=goal_id, operation="todo_terminal",
        )
        raise LocalCoordinationAuthorityUnavailable(
            str(exc), code=exc.code, payload=payload
        ) from exc
    if canonical is None:
        return None
    # The canonical transaction owns missing/role/archive lifecycle decisions.
    # Keep only the optional local validation facts needed by the host adapter.
    target = _todo_by_id(canonical["todos"], todo_id) or {}
    result_descriptor = None
    if completion_result_file is not None:
        try:
            result_descriptor = store_completion_result(
                source=completion_result_file, runtime_root=runtime_root,
                goal_id=goal_id, persist=False,
            )
        except FileNotFoundError:
            if target.get("status") != "done":
                raise
            bound = read_completion_result(
                registry_path=registry_path, runtime_root=runtime_root,
                goal_id=goal_id, todo_id=todo_id,
            )["result"]
            result_descriptor = {key: bound[key] for key in
                                 ("provider", "sha256", "size_bytes", "content_type")}
    with authority_registry_source(registry_path, routing_registry_witness=routing_registry_witness) as registry_source:
        registered, grants = todo_lifecycle_facts(registry_path, goal_id)
        successor_intents = build_successor_intents(
            next_agent_todo=next_agent_todo,
            next_user_todo=next_user_todo,
            next_user_task_class=next_user_task_class,
            next_claimed_by=next_claimed_by,
            next_task_class=next_task_class,
            next_action_kind=next_action_kind,
            next_task_repository=next_task_repository,
            next_required_capabilities=next_required_capabilities,
            next_continuation_policy=next_continuation_policy,
            next_excluded_agents=next_excluded_agents,
        )
        completion_policy_request = (
            build_completion_policy_request(
                registry_path=registry_path,
                goal_id=goal_id,
                claimed_by=claimed_by,
                next_claimed_by=next_claimed_by,
                next_agent_todo=next_agent_todo,
                next_action_kind=next_action_kind,
                next_continuation_policy=next_continuation_policy,
                next_excluded_agents=next_excluded_agents or [],
                self_merged=self_merged,
                evidence=evidence,
            )
            if command == "complete"
            else None
        )
        implicit_monitor_cycle = (
            command == "complete"
            and completion_turn_key is None
            and target.get("task_class") == "continuous_monitor"
        )
        worktree = claim_worktree_candidate() if claim_operation_id is not None else None
        request = {
            "schema_version": ("loopx_local_coordination_todo_terminal_lifecycle_request_v4"
                               if claim_operation_id is not None else _TERMINAL_REQUEST_SCHEMA),
            **({"review_basis": dict(review_basis)} if review_basis is not None else {}),
            **({"expected_todo_text_sha256": expected_todo_text_sha256}
               if expected_todo_text_sha256 is not None or require_captured_todo_text else {}),
            "validation_source_provider_revision": None,
            "runtime_root": str(runtime_root.expanduser().resolve(strict=False)),
            "goal_id": goal_id,
            "todo_id": todo_id,
            "role": role,
            "command": command,
            "actor_agent_id": actor_agent_id,
            "registered_agents": registered,
            "lifecycle_grants": grants,
            "registry_source": registry_source,
            "authority_reason": authority_reason,
            "decision_outcome": decision_outcome,
            "operation_identity": (
                {"kind": "current_monitor_cycle"}
                if implicit_monitor_cycle
                else {"kind": "completion_turn"}
                if command == "complete" and completion_turn_key is not None
                and completion_identity_source == "turn_settlement"
                else {"kind": "explicit", "operation_id": _terminal_operation_id(
                    command=command, goal_id=goal_id, todo_id=todo_id,
                    completion_turn_key=completion_turn_key,
                )}
            ),
            **({"claim_operation_id": claim_operation_id} if claim_operation_id is not None else {}),
            **({"write_worktree": str(worktree)} if worktree is not None else {}),
            "lease_idempotency_key": task_lease_idempotency_key,
            "lease_expected_version": task_lease_expected_version,
            "allow_user_gate_auto_acquire": command == "complete",
            "requested_no_followup": no_followup,
            "requested_completion_turn_key": completion_turn_key,
            "requested_completion_identity_source": completion_identity_source,
            "linked_successor_todo_ids": successor_todo_ids,
            "successor_intents": successor_intents,
            "note": note,
            "evidence": evidence,
            "completion_result": result_descriptor,
            "reason": reason,
            "clear_claim": clear_claim,
            "validation_declaration": None,
            "validation_declaration_sha256": target.get("completion_validation_sha256") if command == "complete" else None,
            "validation_receipt": None,
            "completion_policy_request": completion_policy_request,
            "dry_run": dry_run,
            "observed_at": now_local(),
        }
    result, completion_validation_executed = _dispatch_terminal_with_validation(
        request, registry_path=registry_path, runtime_root=runtime_root,
        state_file=state_file, target=target,
        delivery_workspace=completion_delivery_workspace,
        validation_workspace_path=completion_validation_workspace_path,
        completion_result_file=completion_result_file, result_descriptor=result_descriptor,
    )
    if not isinstance(result, Mapping):
        raise LocalCoordinationAuthorityUnavailable(
            "canonical Todo terminal transaction returned an invalid result",
            code="local_authority_todo_terminal_invalid_result",
            payload={"source_authority": "file_v0"},
        )
    validation_failure = completion_validation_failure(
        result, goal_id=goal_id, todo_id=todo_id, dry_run=dry_run
    )
    if validation_failure is not None:
        return validation_failure
    payload = dict(result)
    # Recovery describes native decisions. Bind its executable arguments to
    # this exact caller route so an explicit registry cannot become a default.
    recovery = payload.get("recovery")
    if isinstance(recovery, dict):
        for step in ("claim", "inspect", "retry", "acquire", "release"):
            descriptor = recovery.get(step)
            if isinstance(descriptor, dict) and isinstance(descriptor.get("cli_args"), list):
                descriptor["cli_args"] = [f"--registry={registry_path}",
                    f"--runtime-root={runtime_root}", "--format", "json", *descriptor["cli_args"]]
    if completion_validation_executed:
        payload["completion_validation_executed"] = True
    if (
        payload.get("status") == "failed"
        and payload.get("failure_kind") == "decision_rejection"
    ):
        raise LocalCoordinationAuthorityRejection(
            str(payload.get("reason") or "canonical Todo terminal request was rejected"),
            code=str(payload.get("reason_code") or "todo_terminal_rejected"),
            payload=payload,
        )
    if (
        payload.get("status") not in _ACCEPTED
        or payload.get("source_authority") not in LOCAL_AUTHORITY_SOURCES
        or payload.get("decision_read_from_provider") is not True
        or payload.get("legacy_fallback_used") is not False
    ):
        raise LocalCoordinationAuthorityUnavailable(
            str(payload.get("reason") or "canonical Todo terminal transaction failed"),
            code=str(
                payload.get("reason_code") or "local_authority_todo_terminal_failed"
            ),
            payload=payload,
        )
    provider_status = str(payload.get("status") or "")
    terminal_decision = payload.get("terminal_decision")
    idempotent_replay = provider_status in {"replayed", "no_change"} or (
        isinstance(terminal_decision, Mapping)
        and terminal_decision.get("idempotent") is True
        and payload.get("changed") is not True
    )
    response = {
        **payload,
        "ok": True,
        "dry_run": dry_run,
        "completed": command == "complete",
        "superseded": command == "supersede",
        "goal_id": goal_id,
        "role": target.get("role") or role,
        "todo_id": todo_id,
        "status": "planned" if dry_run else "done",
        "provider_status": provider_status,
        "idempotent_replay": idempotent_replay,
        "state_file": str(state_file) if state_file is not None else None,
        "project": str(project) if project is not None else None,
        # A receipt replay must also recover an uncheckpointed optional hook.
        "updated_at": payload.get("completed_at") if command == "complete" else (
            payload.get("completed_at") if payload.get("changed") else None
        ),
        "next_todos": payload.get("generated_successors") or [],
        "mutation_authority": terminal_decision,
        "task_lease_fence": terminal_decision,
    }
    return _projection_payload(
        settle_canonical_todo_projection(
            response,
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            project=project,
            state_file=state_file,
        )
    )


def archive_canonical_todos_if_promoted(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    role: str,
    max_active_done: int,
    dry_run: bool,
    project: Path | None = None,
    state_file: Path | None = None,
) -> dict[str, Any] | None:
    """Archive completed canonical Todos within a single request scope."""
    with effect_runtime_request_scope():
        return _archive_canonical_todos_if_promoted_scoped(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            role=role,
            max_active_done=max_active_done,
            dry_run=dry_run,
            project=project,
            state_file=state_file,
        )


def _archive_canonical_todos_if_promoted_scoped(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    role: str,
    max_active_done: int,
    dry_run: bool,
    project: Path | None = None,
    state_file: Path | None = None,
) -> dict[str, Any] | None:
    try:
        authority_read = read_canonical_todos_if_promoted(
            runtime_root=runtime_root, goal_id=goal_id
        )
    except LocalCoordinationAuthorityUnavailable as exc:
        raise_canonical_write_failure(
            {**exc.payload, "error_code": exc.code}, goal_id=goal_id, operation="todo_archive",
        )
        raise
    if authority_read is None:
        return None
    provider_revision = authority_read.get("provider_revision")
    if not isinstance(provider_revision, str) or not provider_revision:
        raise LocalCoordinationAuthorityUnavailable(
            "canonical Todo authority omitted provider revision",
            code="local_authority_todo_archive_revision_missing",
            payload=dict(authority_read),
        )
    result = effect_runtime_result(
        "coordination.local_authority.todo_archive",
        {
            "schema_version": _ARCHIVE_REQUEST_SCHEMA,
            "runtime_root": str(runtime_root.expanduser().resolve(strict=False)),
            "goal_id": goal_id,
            "role": role,
            "max_active_done": max_active_done,
            "operation_id": _archive_operation_id(
                goal_id=goal_id,
                role=role,
                max_active_done=max_active_done,
                provider_revision=provider_revision,
            ),
            "expected_provider_revision": provider_revision,
            "dry_run": dry_run,
            "observed_at": now_local(),
        },
        timeout=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
    )
    if not isinstance(result, Mapping) or result.get("status") not in _ACCEPTED:
        payload = dict(result) if isinstance(result, Mapping) else {}
        raise LocalCoordinationAuthorityUnavailable(
            str(payload.get("reason") or "canonical Todo archive transaction failed"),
            code=str(
                payload.get("reason_code") or "local_authority_todo_archive_failed"
            ),
            payload=payload,
        )
    response = _projection_payload(
        settle_canonical_todo_projection(
            {"ok": True, "dry_run": dry_run, "goal_id": goal_id, **dict(result)},
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            project=project,
            state_file=state_file,
        )
    )
    if (
        not dry_run
        and response.get("moved_count", 0) > 0
        and projection_delivery_requires_ack(response.get("projection_delivery"))
    ):
        # The native owner retains the attempt until its external projection
        # provider succeeds. An ACK failure must preserve the committed result
        # and leave the same attempt available for the next retry.
        try:
            acknowledgement = effect_runtime_result(
                "coordination.local_authority.todo_archive_ack",
                {
                    "schema_version": _ARCHIVE_ACK_REQUEST_SCHEMA,
                    "runtime_root": str(runtime_root.expanduser().resolve(strict=False)),
                    "goal_id": goal_id,
                    "role": role,
                    "operation_id": response.get("operation_id"),
                },
                timeout=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
            )
            response["archive_delivery_ack"] = (
                dict(acknowledgement)
                if isinstance(acknowledgement, Mapping)
                else {"status": "pending", "reason_code": "invalid_archive_ack_result"}
            )
        except Exception as error:  # noqa: BLE001 - the canonical commit already landed
            response["archive_delivery_ack"] = {
                "status": "pending", "reason_code": "archive_ack_unavailable",
                "error_class": error.__class__.__name__, "retryable": True,
            }
    return response


__all__ = [
    "archive_canonical_todos_if_promoted",
    "route_terminal_call",
    "terminal_canonical_todo_if_promoted",
]

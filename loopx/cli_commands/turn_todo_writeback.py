"""Native Todo completion, replan successor materialization, and safe refresh."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..authority import validate_public_safe_text
from ..control_plane.coordination.local_authority import LocalCoordinationAuthorityRejection
from ..control_plane.effect_runtime import EffectRuntimeRemoteError
from ..control_plane.goals.acceptance import GoalAcceptanceRejected
from ..control_plane.quota.execution_preparation import (
    RefreshTaskLeaseUnavailable,
    matching_active_task_lease_preparation,
    prepared_lease_receipt_fields,
)
from ..control_plane.quota.settlement import SettlementIdentity
from ..control_plane.todos.completion_validation_accountability import AccountableCompletionPending
from ..control_plane.todos.list_readback import list_goal_todos
from ..control_plane.todos.mutation_api import (
    add_goal_todo, complete_goal_todo, supersede_goal_todo, update_goal_todo,
)
from ..control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
from ..control_plane.turn_driver.replan_successor import (
    is_todoless_autonomous_replan_plan,
    replan_obligation_trigger_todos,
)
from ..control_plane.turn_driver.replan_successor_publication import (
    STAGED_REPLAN_SUCCESSOR_RESUME_WHEN,
    outcome_contract_snapshot as _outcome_contract_snapshot,
    publish_settled_replan_successor as publish_settled_replan_successor,
    reconcile_settled_replan_successors as reconcile_settled_replan_successors,
    remove_replan_successor_turn_locator as _remove_replan_successor_turn_locator,
    save_replan_successor_turn_locator as _save_replan_successor_turn_locator,
    staged_successor_todo_id as _staged_successor_todo_id,
)
from ..control_plane.work_items.progress_observation import normalize_progress_observation
from ..control_plane.work_items.progress_result import normalize_progress_identifier
from ..control_plane.work_items.replan_settlement import project_todo_lifecycle_settlement_reentry
from ..control_plane.work_items.semantic_replan_writeback import ReplanWritebackRejected
from ..presentation.public_safety import redact_public_text


def resolve_codex_completion_lease(
    runtime_root: Path, identity: SettlementIdentity, proof: Mapping[str, Any], lease_epoch: int,
) -> dict[str, Any]:
    """Use the exact current version of the admitted generation for Todo completion."""
    assert identity.todo_id is not None
    current = matching_active_task_lease_preparation(
        runtime_root=runtime_root, goal_id=identity.goal_id, todo_id=identity.todo_id,
        agent_id=identity.agent_id, prepared_lease=prepared_lease_receipt_fields(proof, lease_epoch=lease_epoch),
    )
    if current is None:
        raise RefreshTaskLeaseUnavailable("The original task lease could not be verified for Todo completion.")
    return dict(current["lease_proof"])


def write_turn_validated_completion(
    *, registry_path: Path, runtime_root_arg: str | None, goal_id: str, todo_id: str,
    completion_turn_key: str, evidence: str, agent_id: str | None,
    expected_todo_text_sha256: str | None = None,
    completion_delivery_workspace: Mapping[str, Any] | None = None,
    completion_validation_workspace_path: Path | None = None,
    task_lease_idempotency_key: str | None = None, task_lease_expected_version: int | None = None,
) -> dict[str, Any]:
    """Complete with evidence and leave the next action in the Turn journal."""
    try:
        return complete_goal_todo(
            registry_path=registry_path, goal_id=goal_id, todo_id=todo_id, role="agent",
            completion_turn_key=completion_turn_key, completion_identity_source="turn_settlement",
            expected_todo_text_sha256=expected_todo_text_sha256, require_captured_todo_text=True,
            completion_delivery_workspace=completion_delivery_workspace,
            completion_validation_workspace_path=completion_validation_workspace_path,
            task_lease_idempotency_key=task_lease_idempotency_key,
            task_lease_expected_version=task_lease_expected_version,
            evidence=evidence, agent_id=agent_id,
            project=None, dry_run=False, runtime_root_arg=runtime_root_arg,
        )
    except LocalCoordinationAuthorityRejection as exc:
        return _rejection_payload(exc, completed=False)


def _rejection_payload(exc: Exception, **extra: object) -> dict[str, Any]:
    if isinstance(exc, StaleCanonicalQuotaSourceError):
        return {"ok": False, "appended": False, "reason": str(exc), "reason_code": exc.code, **extra}
    if isinstance(exc, LocalCoordinationAuthorityRejection):
        diagnostics: dict[str, Any] = dict(exc.payload)
        diagnostics.setdefault("reason_code", exc.code)
        diagnostics.setdefault("reason", str(exc))
        return {**diagnostics, "ok": False, "appended": False, **extra}
    if isinstance(exc, ReplanWritebackRejected):
        code = str((exc.semantic_delta or {}).get("reason_code") or "replan_writeback_rejected").strip()
        return {"ok": False, "appended": False, "reason": str(exc),
                "reason_code": code or "replan_writeback_rejected", **extra}
    if isinstance(exc, GoalAcceptanceRejected):
        return {"ok": False, "appended": False,
                "reason": str(exc.payload.get("error_detail") or exc), "reason_code": exc.code, **extra}
    if isinstance(exc, EffectRuntimeRemoteError):
        return {"ok": False, "appended": False,
                "reason": str(exc), "reason_code": exc.diagnostic_code or "request_error", **extra}
    return {"ok": False, "appended": False, "reason": str(exc), **extra}


def _replan_progress_observation(result: Mapping[str, Any], *, obligation_id: str | None) -> dict[str, Any] | None:
    if isinstance(result.get("progress_observation"), Mapping):
        return dict(result["progress_observation"])
    successor = result.get("replan_successor")
    if not isinstance(successor, Mapping) or successor.get("mode") != "settle_no_followup" or not obligation_id:
        return None
    vision = result.get("agent_vision")
    raw_refs = (vision.get("path_delta", {}).get("evidence_refs")
                if isinstance(vision, Mapping) and isinstance(vision.get("path_delta"), Mapping) else None)
    evidence_ids = [
        ident for item in (raw_refs if isinstance(raw_refs, list) else [])
        if isinstance(item, str) and (ident := normalize_progress_identifier(item.strip()))
    ] or [f"replan:{obligation_id}"]
    return normalize_progress_observation({
        "schema_version": "typed_progress_observation_v0", "result_class": "no_followup",
        "coverage_scope_id": f"todo-lifecycle:{obligation_id}", "evidence_ids": evidence_ids,
    })


def refresh_turn_candidate(
    result: dict[str, object], *, refresh_state_fn: Callable[..., dict[str, object]],
    split_vision_fn: Callable[[dict[str, object]], tuple[dict[str, object] | None, dict[str, object] | None]],
    registry_path: Path, runtime_root_arg: str | None, goal_id: str, agent_id: str,
    selected_todo: Mapping[str, Any], settlement_identity: SettlementIdentity,
    delivery_workspace_path: Path | None, task_lease_proof: Mapping[str, Any] | None,
    rebound_lease_active: bool, retry_failed_turn: bool, no_global_sync: bool,
    goal_ref: Mapping[str, object] | None, completion_todo_id: str | None = None,
    completion_turn_key: str | None = None, staged_replan_successor_todo_id: str | None = None,
    dry_run: bool = False, retain_pending_completion: bool = False,
    expected_writeback_source: str | None = None, ordinary_todo: bool = False,
) -> dict[str, object]:
    """Run refresh_state_run safely for preview or writeback settlement."""
    result_kind = str(result.get("result_kind") or "")
    if result_kind in {"repair_required", "replan_required"}:
        if (
            not str(selected_todo.get("todo_id") or "")
            and not settlement_identity.replan_obligation_id
            and not settlement_identity.work_lane_obligation_id
        ):
            raise ValueError(f"{result_kind} requires one selected todo for typed writeback")
    vision, explore_result = split_vision_fn(result)
    # Requiring a different next step does not acknowledge a completed
    # autonomous replan. Map ordinary same-path work like Quota closeout.
    same_path_progress = (
        ordinary_todo and result.get("path_delta_mode") == "unchanged"
        and result.get("delivery_outcome") == "outcome_progress"
        and vision is None and result.get("replan_successor") is None
        and bool(result.get("work_evidence"))
    )
    recovery_turn_id = (settlement_identity.turn_instance_id
                        if retry_failed_turn and not dry_run and completion_turn_key == settlement_identity.turn_instance_id else None)
    refresh_lease = None if completion_todo_id is not None and (recovery_turn_id is None or rebound_lease_active) else task_lease_proof
    kwargs: dict[str, Any] = dict(
        registry_path=registry_path, runtime_root_override=runtime_root_arg, goal_id=goal_id,
        project=None, state_file=None, classification=str(result["classification"]),
        recommended_action=str(result["recommended_action"]),
        delivery_batch_scale=str(result["delivery_batch_scale"]), delivery_outcome=str(result["delivery_outcome"]),
        delivery_workspace_path=delivery_workspace_path, todo_id=settlement_identity.todo_id,
        replan_obligation_id=settlement_identity.replan_obligation_id, turn_instance_id=settlement_identity.turn_instance_id,
        agent_id=agent_id, progress_scope="goal",
        turn_journal_key=result.get("turn_key"),
        autonomous_replan_recorded=result_kind == "replan_required" and not same_path_progress,
        progress_observation=_replan_progress_observation(result, obligation_id=settlement_identity.replan_obligation_id),
        agent_vision_packet=vision, explore_result=explore_result,
        vision_unchanged_reason=str(result.get("vision_unchanged_reason") or "") or None,
        completion_todo_id=completion_todo_id, completion_turn_key=completion_turn_key,
        dry_run=dry_run, sync_global=not no_global_sync, goal_ref=goal_ref, task_lease_proof=refresh_lease,
        allow_same_generation_lease_renewal=refresh_lease is not None, validation_recovery_turn_instance_id=recovery_turn_id,
        **({"expected_writeback_source": expected_writeback_source} if expected_writeback_source is not None else {}),
        **({"staged_replan_successor_todo_id": staged_replan_successor_todo_id,
            "staged_replan_successor_spec": result.get("replan_successor")}
           if staged_replan_successor_todo_id is not None else {}),
    )
    if dry_run:
        return refresh_state_fn(**kwargs)
    from ..control_plane.goals.turn_publication import publication_constraints

    kwargs.update(publication_constraints())
    try:
        return refresh_state_fn(**kwargs)
    except RefreshTaskLeaseUnavailable:
        raise
    except AccountableCompletionPending as exc:
        if retain_pending_completion:
            # The delegation owner must be able to settle the saved result
            # and validation after completing the bound Todo.
            raise
        return _rejection_payload(exc)
    except (
        ReplanWritebackRejected,
        LocalCoordinationAuthorityRejection,
        GoalAcceptanceRejected,
        ValueError,
    ) as exc:
        return _rejection_payload(exc)
    except EffectRuntimeRemoteError as exc:
        if exc.diagnostic_code != "request_error":
            raise
        return _rejection_payload(exc)


def _validate_requested_outcome_id(
    *,
    registry_path: Path,
    runtime_root: Path,
    settlement_identity: SettlementIdentity,
    requested_outcome_id: str | None,
) -> None:
    if not requested_outcome_id:
        return
    _, outcomes, _ = _outcome_contract_snapshot(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=settlement_identity.goal_id,
        agent_id=settlement_identity.agent_id,
    )
    match = next((o for o in outcomes if o.get("id") == requested_outcome_id), None)
    if match is None or match.get("owner_agent_id") != settlement_identity.agent_id:
        raise ValueError(f"replan_successor outcome_id {requested_outcome_id!r} is unavailable")


def _run_successor_add(
    spec: Mapping[str, Any], *, registry_path: Path, runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity, dry_run: bool, staged_deferred: bool = False,
) -> dict[str, Any]:
    stage = not dry_run and staged_deferred
    return add_goal_todo(
        registry_path=registry_path, runtime_root_arg=runtime_root_arg, goal_id=settlement_identity.goal_id,
        role="agent", claimed_by=settlement_identity.agent_id, agent_id=settlement_identity.agent_id,
        task_class="advancement_task", status="deferred" if stage else "open",
        resume_when="resume_at:9999-12-31T23:59:59Z" if stage else None,
        text=str(spec["text"]), priority=str(spec.get("priority") or "P1"),
        action_kind=str(spec["action_kind"]), monitor_metadata={"target_key": str(spec["target_key"])},
        replan_obligation_id=settlement_identity.replan_obligation_id,
        project=None, dry_run=dry_run, operation_id=f"turn-replan-successor:{settlement_identity.effect_id}",
    )


def _settle_trigger_todos(
    plan: Mapping[str, Any], *, registry_path: Path, runtime_root: Path,
    runtime_root_arg: str | None, settlement_identity: SettlementIdentity, dry_run: bool,
) -> list[dict[str, Any]]:
    triggers = replan_obligation_trigger_todos(plan)
    if not triggers:
        return []
    reentry = project_todo_lifecycle_settlement_reentry(
        goal_id=settlement_identity.goal_id, runtime_root=str(runtime_root),
        triggers=triggers, lifecycle_actor_args=[], quota_scoped_args=[],
    )
    return [complete_goal_todo(
        registry_path=registry_path, runtime_root_arg=runtime_root_arg, goal_id=settlement_identity.goal_id,
        todo_id=str(t["todo_id"]), role="agent", agent_id=settlement_identity.agent_id,
        completion_turn_key=str(t["completion_turn_key"]), completion_identity_source="lifecycle_reentry",
        no_followup=True, project=None, dry_run=dry_run,
    ) for t in reentry["triggers"]]


def _lookup_todo_status(
    *, registry_path: Path, runtime_root_arg: str | None, goal_id: str, todo_id: str,
) -> str | None:
    listed = list_goal_todos(
        registry_path=registry_path, goal_id=goal_id,
        runtime_root_arg=runtime_root_arg,
    )
    match = next((t for t in listed.get("todos") or [] if isinstance(t, Mapping) and t.get("todo_id") == todo_id), None)
    return str(match.get("status") or "") if isinstance(match, Mapping) else None


_MAX_DEFER_CAS_ATTEMPTS = 3


def _read_active_todo_snapshot(
    *, registry_path: Path, runtime_root_arg: str | None, goal_id: str, todo_id: str,
) -> tuple[Mapping[str, Any] | None, str | None]:
    listed = list_goal_todos(
        registry_path=registry_path,
        runtime_root_arg=runtime_root_arg,
        goal_id=goal_id,
        role="agent",
        todo_id=todo_id,
        read_scope="active",
        include_acceptance=False,
    )
    raw_todo = listed.get("todo")
    matched = (
        raw_todo
        if isinstance(raw_todo, Mapping) and raw_todo.get("todo_id") == todo_id
        else next(
            (
                t
                for t in (listed.get("todos") or [])
                if isinstance(t, Mapping) and t.get("todo_id") == todo_id
            ),
            None,
        )
    )
    authority_read = listed.get("authority_read")
    expected_provider_revision = (
        authority_read.get("provider_revision")
        if isinstance(authority_read, Mapping)
        and isinstance(authority_read.get("provider_revision"), str)
        else None
    )
    return matched, expected_provider_revision


def _safe_lookup_todo_status(
    *, registry_path: Path, runtime_root_arg: str | None, goal_id: str, todo_id: str,
) -> str | None:
    try:
        return _lookup_todo_status(
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
            goal_id=goal_id,
            todo_id=todo_id,
        )
    except Exception:  # noqa: BLE001 - best-effort status readback during abort diagnostics
        return None


def defer_staged_replan_successor(
    *, registry_path: Path, runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity, todo_id: str,
) -> dict[str, Any]:
    """Hold a staged replan successor non-runnable until writeback settles."""
    for attempt in range(_MAX_DEFER_CAS_ATTEMPTS):
        matched, expected_provider_revision = _read_active_todo_snapshot(
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
            goal_id=settlement_identity.goal_id,
            todo_id=todo_id,
        )
        if matched is None or matched.get("status") != "open":
            return {
                "ok": True,
                "changed": False,
                "status": "already_non_runnable",
                "current_status": str(matched.get("status") or "") if matched is not None else None,
                "todo_id": todo_id,
            }
        try:
            updated = update_goal_todo(
                registry_path=registry_path,
                runtime_root_arg=runtime_root_arg,
                goal_id=settlement_identity.goal_id,
                todo_id=todo_id,
                role="agent",
                agent_id=settlement_identity.agent_id,
                status="deferred",
                resume_when=STAGED_REPLAN_SUCCESSOR_RESUME_WHEN,
                reason="Staged replan successor awaiting writeback settlement.",
                update_operation_id=f"turn-replan-defer:{settlement_identity.effect_id}:{uuid4().hex[:12]}",
                update_expected_provider_revision=expected_provider_revision or None,
            )
            return {**updated, "current_status": "deferred"}
        except LocalCoordinationAuthorityRejection as exc:
            after_matched, after_revision = _read_active_todo_snapshot(
                registry_path=registry_path,
                runtime_root_arg=runtime_root_arg,
                goal_id=settlement_identity.goal_id,
                todo_id=todo_id,
            )
            if after_matched is None or after_matched.get("status") != "open":
                return {
                    "ok": True,
                    "changed": False,
                    "status": "already_non_runnable",
                    "current_status": (
                        str(after_matched.get("status") or "")
                        if after_matched is not None
                        else None
                    ),
                    "todo_id": todo_id,
                }
            if (
                exc.code == "provider_revision_mismatch"
                and after_revision != expected_provider_revision
                and attempt + 1 < _MAX_DEFER_CAS_ATTEMPTS
            ):
                continue
            raise
    raise RuntimeError("unreachable defer_staged_replan_successor loop exit")


def write_turn_stop_resume_when(
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity,
    todo_id: str,
    resume_when: str,
    reason: str | None = None,
    task_lease_idempotency_key: str | None = None,
    task_lease_expected_version: int | None = None,
) -> dict[str, Any]:
    """Persist a validated Core resume_when onto the bound Todo for a stop result (zero quota spend)."""
    from ..control_plane.todos.contract import normalize_supported_todo_resume_when

    normalized_resume = normalize_supported_todo_resume_when(resume_when.strip())
    if normalized_resume is None:
        return {
            "ok": False,
            "changed": False,
            "todo_id": todo_id,
            "resume_when": resume_when,
            "reason_code": "unsupported_resume_when",
            "reason": "resume_when must be a supported Core resume condition",
        }
    if normalized_resume == f"todo_done:{todo_id}":
        return {
            "ok": False,
            "changed": False,
            "todo_id": todo_id,
            "resume_when": normalized_resume,
            "reason_code": "self_reference_resume_when",
            "reason": "bound Todo cannot wait on itself",
        }
    bounded_reason = (
        redact_public_text(reason.strip(), limit=240)
        if isinstance(reason, str) and reason.strip()
        else "Turn stopped with typed Core resume_when condition."
    )
    for attempt in range(_MAX_DEFER_CAS_ATTEMPTS):
        matched, expected_provider_revision = _read_active_todo_snapshot(
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
            goal_id=settlement_identity.goal_id,
            todo_id=todo_id,
        )
        current_status = str(matched.get("status") or "") if isinstance(matched, Mapping) else None
        if matched is None or current_status not in {"open", "deferred"}:
            return {
                "ok": True,
                "changed": False,
                "status": "already_non_runnable",
                "current_status": current_status,
                "todo_id": todo_id,
                "resume_when": normalized_resume,
            }
        existing_resume = matched.get("resume_when")
        if isinstance(existing_resume, str) and existing_resume.strip() == normalized_resume:
            return {
                "ok": True,
                "changed": False,
                "status": "already_waiting",
                "current_status": current_status,
                "todo_id": todo_id,
                "resume_when": normalized_resume,
            }
        try:
            updated = update_goal_todo(
                registry_path=registry_path,
                runtime_root_arg=runtime_root_arg,
                goal_id=settlement_identity.goal_id,
                todo_id=todo_id,
                role="agent",
                agent_id=settlement_identity.agent_id,
                status=current_status,
                resume_when=normalized_resume,
                reason=bounded_reason,
                update_operation_id=f"turn-stop-resume-when:{settlement_identity.effect_id}:{attempt}",
                update_expected_provider_revision=expected_provider_revision or None,
                task_lease_idempotency_key=task_lease_idempotency_key,
                task_lease_expected_version=task_lease_expected_version,
            )
            return {
                "ok": True,
                "changed": True,
                "status": "resume_when_written",
                "current_status": current_status,
                "todo_id": todo_id,
                "resume_when": normalized_resume,
                **(
                    {"provider_revision": updated.get("provider_revision")}
                    if isinstance(updated, Mapping) and updated.get("provider_revision")
                    else {}
                ),
            }
        except LocalCoordinationAuthorityRejection as exc:
            after_matched, after_revision = _read_active_todo_snapshot(
                registry_path=registry_path,
                runtime_root_arg=runtime_root_arg,
                goal_id=settlement_identity.goal_id,
                todo_id=todo_id,
            )
            after_status = (
                str(after_matched.get("status") or "")
                if isinstance(after_matched, Mapping)
                else None
            )
            if after_matched is None or after_status not in {"open", "deferred"}:
                return {
                    "ok": True,
                    "changed": False,
                    "status": "already_non_runnable",
                    "current_status": after_status,
                    "todo_id": todo_id,
                    "resume_when": normalized_resume,
                }
            if (
                exc.code == "provider_revision_mismatch"
                and after_revision != expected_provider_revision
                and attempt + 1 < _MAX_DEFER_CAS_ATTEMPTS
            ):
                continue
            return _rejection_payload(
                exc,
                changed=False,
                todo_id=todo_id,
                resume_when=normalized_resume,
            )
        except (ValueError, EffectRuntimeRemoteError) as exc:
            return _rejection_payload(
                exc,
                changed=False,
                todo_id=todo_id,
                resume_when=normalized_resume,
            )
    return {
        "ok": False,
        "changed": False,
        "todo_id": todo_id,
        "resume_when": normalized_resume,
        "reason_code": "provider_revision_mismatch",
        "reason": "stop resume_when writeback exhausted CAS retries",
    }


def cleanup_staged_replan_successor_on_abort(
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity,
    staged_successor: Mapping[str, str],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Defer a staged successor on abort without masking the primary writeback failure."""
    todo_id = str(staged_successor["todo_id"])
    try:
        defer_res = defer_staged_replan_successor(
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
            settlement_identity=settlement_identity,
            todo_id=todo_id,
        )
        cur_status = str(defer_res.get("current_status") or "deferred")
        return {**staged_successor, "status": cur_status}, None
    except Exception as cleanup_exc:  # noqa: BLE001 - preserve primary writeback failure and attach cleanup diagnostic
        lookup_status = _safe_lookup_todo_status(
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
            goal_id=settlement_identity.goal_id,
            todo_id=todo_id,
        )
        known_status = lookup_status if isinstance(lookup_status, str) and lookup_status else None
        diag = _rejection_payload(
            cleanup_exc,
            todo_id=todo_id,
            **({"current_status": known_status} if known_status is not None else {}),
        )
        return (
            {
                **staged_successor,
                **({"status": known_status} if known_status is not None else {}),
                "cleanup_pending": True,
                "cleanup_error": diag,
            },
            diag,
        )


def _cleanup_materialization_abort(
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity,
    staged_successor: dict[str, str] | None,
    expected_todo_id: str,
    expected_outcome_id: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Cleanup a confirmed staged successor or probe/report an uncertain deterministic successor ID."""
    if staged_successor is not None:
        return cleanup_staged_replan_successor_on_abort(
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
            settlement_identity=settlement_identity,
            staged_successor=staged_successor,
        )
    if not expected_todo_id:
        return None, None
    candidate = {"todo_id": expected_todo_id, **({"outcome_id": expected_outcome_id} if expected_outcome_id else {})}
    try:
        defer_res = defer_staged_replan_successor(
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
            settlement_identity=settlement_identity,
            todo_id=expected_todo_id,
        )
        raw_status = defer_res.get("current_status")
        if not isinstance(raw_status, str) or not raw_status:
            return None, None
        return {**candidate, "status": raw_status}, None
    except Exception as cleanup_exc:  # noqa: BLE001 - preserve primary error and report unverified locator
        lookup_status = _safe_lookup_todo_status(
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
            goal_id=settlement_identity.goal_id,
            todo_id=expected_todo_id,
        )
        known_status = lookup_status if isinstance(lookup_status, str) and lookup_status else None
        diag = _rejection_payload(
            cleanup_exc,
            todo_id=expected_todo_id,
            **({"current_status": known_status} if known_status is not None else {}),
        )
        return (
            {
                **candidate,
                **({"status": known_status} if known_status is not None else {}),
                "cleanup_pending": True,
                "cleanup_error": diag,
            },
            diag,
        )


def materialize_replan_successor_before_refresh(
    plan: Mapping[str, Any], result: Mapping[str, Any], *, registry_path: Path,
    runtime_root: Path, runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity, selected_todo: Mapping[str, Any],
    abort_metadata_sink: dict[str, object] | None = None,
) -> tuple[dict[str, str] | None, dict[str, object] | None]:
    """Idempotently stage replan_successor non-runnable before refresh_state_run."""
    spec = result.get("replan_successor")
    if not settlement_identity.replan_obligation_id or selected_todo or not isinstance(spec, Mapping):
        return None, None
    staged_successor: dict[str, str] | None = None
    expected_todo_id = ""
    expected_outcome_id = ""
    try:
        if spec.get("mode") == "create_successor":
            raw_oid = spec.get("outcome_id")
            outcome_id = str(raw_oid) if isinstance(raw_oid, str) and raw_oid else ""
            expected_outcome_id = outcome_id
            expected_todo_id = _staged_successor_todo_id(settlement_identity)
            _validate_requested_outcome_id(
                registry_path=registry_path,
                runtime_root=runtime_root,
                settlement_identity=settlement_identity,
                requested_outcome_id=outcome_id or None,
            )
            raw_tx = plan.get("transaction")
            tx = raw_tx if isinstance(raw_tx, Mapping) else {}
            turn_key = str(tx.get("turn_key") or "")
            if turn_key:
                _save_replan_successor_turn_locator(
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    runtime_root_arg=runtime_root_arg,
                    settlement_identity=settlement_identity,
                    todo_id=expected_todo_id,
                    turn_key=turn_key,
                    requested_outcome_id=outcome_id or None,
                )
            created = _run_successor_add(spec, registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                                       settlement_identity=settlement_identity, dry_run=False, staged_deferred=True)
            todo_id = str(created.get("todo_id") or "")
            if not todo_id:
                return None, {"ok": False, "appended": False, "reason": "replan successor creation omitted todo_id"}
            staged_successor = {"todo_id": todo_id, **({"outcome_id": outcome_id} if outcome_id else {})}
            if created.get("already_exists") or created.get("status") in {"recovered", "replayed"}:
                if _lookup_todo_status(
                    registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                    goal_id=settlement_identity.goal_id, todo_id=todo_id,
                ) == "open":
                    defer_staged_replan_successor(
                        registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                        settlement_identity=settlement_identity, todo_id=todo_id,
                    )
            return staged_successor, None
        if spec.get("mode") == "settle_no_followup":
            prior_id = _staged_successor_todo_id(settlement_identity)
            if _lookup_todo_status(
                registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                goal_id=settlement_identity.goal_id, todo_id=prior_id,
            ) == "deferred":
                supersede_goal_todo(
                    registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                    goal_id=settlement_identity.goal_id, todo_id=prior_id, role="agent",
                    agent_id=settlement_identity.agent_id,
                    reason="Retried autonomous replan switched to settle_no_followup.",
                )
            _remove_replan_successor_turn_locator(
                registry_path=registry_path,
                runtime_root=runtime_root,
                runtime_root_arg=runtime_root_arg,
                goal_id=settlement_identity.goal_id,
                todo_id=prior_id,
            )
            _settle_trigger_todos(plan, registry_path=registry_path, runtime_root=runtime_root,
                                  runtime_root_arg=runtime_root_arg, settlement_identity=settlement_identity, dry_run=False)
        return None, None
    except RefreshTaskLeaseUnavailable:
        staged_info_lease, cleanup_diag_lease = _cleanup_materialization_abort(
            registry_path=registry_path, runtime_root_arg=runtime_root_arg,
            settlement_identity=settlement_identity, staged_successor=staged_successor,
            expected_todo_id=expected_todo_id, expected_outcome_id=expected_outcome_id,
        )
        if abort_metadata_sink is not None:
            if staged_info_lease is not None:
                abort_metadata_sink["staged_replan_successor"] = staged_info_lease
            if cleanup_diag_lease is not None:
                abort_metadata_sink["cleanup_diagnostics"] = cleanup_diag_lease
        raise
    except (ValueError, LocalCoordinationAuthorityRejection, GoalAcceptanceRejected) as exc:
        staged_info, cleanup_diag = _cleanup_materialization_abort(
            registry_path=registry_path, runtime_root_arg=runtime_root_arg,
            settlement_identity=settlement_identity, staged_successor=staged_successor,
            expected_todo_id=expected_todo_id, expected_outcome_id=expected_outcome_id,
        )
        if staged_info is not None:
            return None, _rejection_payload(
                exc,
                staged_replan_successor=staged_info,
                **({"cleanup_diagnostics": cleanup_diag} if cleanup_diag is not None else {}),
            )
        return None, _rejection_payload(exc)
    except EffectRuntimeRemoteError as exc:
        staged_info_opt, cleanup_diag_opt = _cleanup_materialization_abort(
            registry_path=registry_path, runtime_root_arg=runtime_root_arg,
            settlement_identity=settlement_identity, staged_successor=staged_successor,
            expected_todo_id=expected_todo_id, expected_outcome_id=expected_outcome_id,
        )
        if exc.diagnostic_code != "request_error":
            if abort_metadata_sink is not None:
                if staged_info_opt is not None:
                    abort_metadata_sink["staged_replan_successor"] = staged_info_opt
                if cleanup_diag_opt is not None:
                    abort_metadata_sink["cleanup_diagnostics"] = cleanup_diag_opt
            raise
        extra: dict[str, Any] = {}
        if staged_info_opt is not None:
            extra["staged_replan_successor"] = staged_info_opt
        if cleanup_diag_opt is not None:
            extra["cleanup_diagnostics"] = cleanup_diag_opt
        return None, _rejection_payload(exc, **extra)
    except Exception:
        staged_info_unhandled, cleanup_diag_unhandled = _cleanup_materialization_abort(
            registry_path=registry_path, runtime_root_arg=runtime_root_arg,
            settlement_identity=settlement_identity, staged_successor=staged_successor,
            expected_todo_id=expected_todo_id, expected_outcome_id=expected_outcome_id,
        )
        if abort_metadata_sink is not None:
            if staged_info_unhandled is not None:
                abort_metadata_sink["staged_replan_successor"] = staged_info_unhandled
            if cleanup_diag_unhandled is not None:
                abort_metadata_sink["cleanup_diagnostics"] = cleanup_diag_unhandled
        raise


def _safe_validation_summary(prefix: str, detail: object = "") -> str:
    raw = str(detail or "").strip()
    candidate = redact_public_text(f"{prefix}: {raw}" if raw else prefix, limit=236)
    try:
        validate_public_safe_text("task_validation.summary", candidate)
        return candidate
    except ValueError:
        return prefix


def _is_missing_dry_run_successor_rejection(exc: ReplanWritebackRejected) -> bool:
    delta = exc.semantic_delta or {}
    required = delta.get("required_any_of")
    accepts_successor = isinstance(required, list) and "new_runnable_successor" in required
    if reason := delta.get("reason_code"):
        # The validated create preview has no durable Todo yet. Only an empty
        # frontier that explicitly accepts that Todo can await materialization.
        # The actual writeback must still qualify the runnable successor.
        return reason == "replan_empty_frontier_requires_actionable_transition" and accepts_successor
    obligation = exc.obligation or {}
    if accepts_successor:
        return True
    satisfying = obligation.get("satisfying_semantic_outcomes")
    return (
        obligation.get("resolution_mode") == "todo_lifecycle_settlement"
        or (isinstance(satisfying, list) and "new_runnable_successor" in satisfying)
    )


def build_replan_task_validator(
    *, caller_validator: Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]] | None,
    validation_command_scope: str = "all",
    registry_path: Path, runtime_root: Path, runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity, refresh_candidate: Callable[..., dict[str, object]],
) -> Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]]:
    """Compose optional caller validator with native Todo-less replan validation."""
    def validate_replan(plan: Mapping[str, Any], result: Mapping[str, Any]) -> Mapping[str, Any]:
        has_reflection = bool(str(result.get("reward_memory_reflection_json") or "").strip())
        skip_caller = (
            validation_command_scope == "selected_todo"
            and is_todoless_autonomous_replan_plan(plan)
            and not has_reflection
        )
        caller_verdict = (
            caller_validator(plan, result)
            if caller_validator is not None and not skip_caller
            else None
        )
        if caller_verdict is not None and caller_verdict.get("status") not in {"passed", "progress"}:
            return caller_verdict
        reflection = (dict(caller_verdict["reward_memory_reflection_validation"])
                      if caller_verdict and isinstance(caller_verdict.get("reward_memory_reflection_validation"), Mapping) else None)
        if result.get("result_kind") != "replan_required":
            return {"status": "failed", "validator_kind": "callback",
                    "summary": "autonomous replan requires result_kind replan_required", "recovery_kind": "replan_required"}
        spec = result.get("replan_successor")
        try:
            if isinstance(spec, Mapping):
                if spec.get("mode") == "create_successor":
                    _run_successor_add(spec, registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                                       settlement_identity=settlement_identity, dry_run=True)
                    _validate_requested_outcome_id(
                        registry_path=registry_path,
                        runtime_root=runtime_root,
                        settlement_identity=settlement_identity,
                        requested_outcome_id=(
                            spec["outcome_id"]
                            if isinstance(spec.get("outcome_id"), str) and spec["outcome_id"]
                            else None
                        ),
                    )
                    try:
                        preview = refresh_candidate(dict(result), dry_run=True)
                    except ReplanWritebackRejected as preview_exc:
                        if not _is_missing_dry_run_successor_rejection(preview_exc):
                            raise
                    else:
                        if preview.get("ok") is not True:
                            reason = preview.get("reason") or preview.get("error") or "preview failed"
                            return {
                                "status": "failed",
                                "validator_kind": "callback",
                                "summary": _safe_validation_summary("independent native semantic replan preview rejected", reason),
                                "recovery_kind": "repair_required",
                            }
                elif spec.get("mode") == "settle_no_followup":
                    settled = _settle_trigger_todos(plan, registry_path=registry_path, runtime_root=runtime_root,
                                                    runtime_root_arg=runtime_root_arg, settlement_identity=settlement_identity, dry_run=True)
                    try:
                        preview = refresh_candidate(dict(result), dry_run=True)
                    except ReplanWritebackRejected as preview_exc:
                        if not settled or (preview_exc.semantic_delta or {}).get("reason_code") != "todo_no_followup_settlement_required":
                            raise
                    else:
                        if preview.get("ok") is not True:
                            reason = preview.get("reason") or preview.get("error") or "preview failed"
                            return {"status": "failed", "validator_kind": "callback",
                                    "summary": _safe_validation_summary("independent native semantic replan no-followup preview failed", reason),
                                    "recovery_kind": "replan_required" if not settled else "repair_required"}
                passed, label = True, "independent native semantic replan successor preview passed"
            else:
                preview = refresh_candidate(dict(result), dry_run=True)
                passed = preview.get("ok") is True
                label = (
                    "independent native semantic replan preview passed"
                    if passed
                    else _safe_validation_summary(
                        "independent native semantic replan preview failed",
                        preview.get("reason") or preview.get("error") or "",
                    )
                )
        except EffectRuntimeRemoteError as exc:
            if exc.diagnostic_code != "request_error":
                raise
            return {"status": "failed", "validator_kind": "callback",
                    "summary": _safe_validation_summary("independent native semantic replan preview rejected", exc),
                    "recovery_kind": "repair_required"}
        except ReplanWritebackRejected as exc:
            code = str((exc.semantic_delta or {}).get("reason_code") or "replan_writeback_rejected").strip() or "replan_writeback_rejected"
            return {"status": "failed", "validator_kind": "callback",
                    "summary": _safe_validation_summary(f"independent native semantic replan preview rejected ({code})", exc),
                    "recovery_kind": "replan_required"}
        except RefreshTaskLeaseUnavailable:
            raise
        except (ValueError, LocalCoordinationAuthorityRejection, GoalAcceptanceRejected) as exc:
            return {"status": "failed", "validator_kind": "callback",
                    "summary": _safe_validation_summary("independent native semantic replan preview rejected", exc),
                    "recovery_kind": "repair_required"}
        return {"status": "passed" if passed else "failed", "validator_kind": "callback", "summary": label,
                **({"recovery_kind": "repair_required"} if not passed else {}),
                **({"reward_memory_reflection_validation": reflection} if passed and reflection is not None else {})}

    return validate_replan

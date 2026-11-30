"""Native Todo completion, replan successor materialization, and safe refresh."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..authority import validate_public_safe_text
from ..control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityRejection, local_authority_is_promoted,
)
from ..control_plane.effect_runtime import EffectRuntimeRemoteError
from ..control_plane.goals.acceptance import (
    GoalAcceptanceRejected, inspect_goal_acceptance, public_goal_acceptance, refine_goal_outcome,
)
from ..control_plane.quota.execution_preparation import RefreshTaskLeaseUnavailable
from ..control_plane.quota.settlement import SettlementIdentity, read_heartbeat_settlement
from ..control_plane.todos.list_readback import list_goal_todos
from ..control_plane.todos.mutation_api import (
    add_goal_todo, complete_goal_todo, supersede_goal_todo, update_goal_todo,
)
from ..control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path
from ..control_plane.turn_driver.replan_successor import (
    is_todoless_autonomous_replan_plan,
    replan_obligation_trigger_todos,
)
from ..control_plane.work_items.progress_observation import normalize_progress_observation
from ..control_plane.work_items.progress_result import normalize_progress_identifier
from ..control_plane.work_items.replan_settlement import project_todo_lifecycle_settlement_reentry
from ..control_plane.work_items.semantic_replan_writeback import ReplanWritebackRejected
from ..presentation.public_safety import redact_public_text


def write_turn_validated_completion(
    *, registry_path: Path, runtime_root_arg: str | None, goal_id: str, todo_id: str,
    completion_turn_key: str, evidence: str, note: str, agent_id: str | None,
    expected_todo_text_sha256: str | None = None,
    completion_delivery_workspace: Mapping[str, Any] | None = None,
    completion_validation_workspace_path: Path | None = None,
    task_lease_idempotency_key: str | None = None, task_lease_expected_version: int | None = None,
) -> dict[str, Any]:
    """Complete one validated Todo under the effective runtime root."""
    try:
        return complete_goal_todo(
            registry_path=registry_path, goal_id=goal_id, todo_id=todo_id, role="agent",
            completion_turn_key=completion_turn_key, completion_identity_source="turn_settlement",
            expected_todo_text_sha256=expected_todo_text_sha256, require_captured_todo_text=True,
            completion_delivery_workspace=completion_delivery_workspace,
            completion_validation_workspace_path=completion_validation_workspace_path,
            task_lease_idempotency_key=task_lease_idempotency_key,
            task_lease_expected_version=task_lease_expected_version,
            evidence=evidence, note=note, agent_id=agent_id,
            project=None, dry_run=False, runtime_root_arg=runtime_root_arg,
        )
    except LocalCoordinationAuthorityRejection as exc:
        return _rejection_payload(exc, completed=False)


def _rejection_payload(exc: Exception, **extra: object) -> dict[str, Any]:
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
    dry_run: bool = False,
) -> dict[str, object]:
    """Run refresh_state_run safely for preview or writeback settlement."""
    result_kind = str(result.get("result_kind") or "")
    if result_kind in {"repair_required", "replan_required"}:
        if not str(selected_todo.get("todo_id") or "") and not settlement_identity.replan_obligation_id:
            raise ValueError(f"{result_kind} requires one selected todo for typed writeback")
    vision, explore_result = split_vision_fn(result)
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
        agent_id=agent_id, progress_scope="goal", autonomous_replan_recorded=result_kind == "replan_required",
        progress_observation=_replan_progress_observation(result, obligation_id=settlement_identity.replan_obligation_id),
        agent_vision_packet=vision, explore_result=explore_result,
        vision_unchanged_reason=str(result.get("vision_unchanged_reason") or "") or None,
        completion_todo_id=completion_todo_id, completion_turn_key=completion_turn_key,
        dry_run=dry_run, sync_global=not no_global_sync, goal_ref=goal_ref, task_lease_proof=refresh_lease,
        allow_same_generation_lease_renewal=refresh_lease is not None, validation_recovery_turn_instance_id=recovery_turn_id,
        **({"staged_replan_successor_todo_id": staged_replan_successor_todo_id}
           if staged_replan_successor_todo_id is not None else {}),
    )
    if dry_run:
        return refresh_state_fn(**kwargs)
    try:
        return refresh_state_fn(**kwargs)
    except RefreshTaskLeaseUnavailable:
        raise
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


def _outcome_contract_snapshot(
    *, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    acceptance = public_goal_acceptance(inspect_goal_acceptance(
        registry_path=registry_path, goal_id=goal_id, runtime_root=str(runtime_root),
        agent_id=agent_id, include_work_details=False,
    ))
    contract = acceptance.get("goal_acceptance_contract")
    reqs = contract.get("outcome_requirements") if isinstance(contract, Mapping) else {}
    reqs_map = reqs if isinstance(reqs, Mapping) else {}
    return (str(acceptance.get("provider_revision") or ""),
            [dict(o) for o in (reqs_map.get("outcomes") or []) if isinstance(o, Mapping)],
            [dict(g) for g in (reqs_map.get("acceptance_gaps") or []) if isinstance(g, Mapping)])


def _link_successor_to_outcomes(
    *, registry_path: Path, runtime_root: Path, settlement_identity: SettlementIdentity,
    todo_id: str, requested_outcome_id: str | None,
) -> None:
    if not requested_outcome_id and not local_authority_is_promoted(runtime_root=runtime_root, goal_id=settlement_identity.goal_id):
        return
    rev, outcomes, gaps = _outcome_contract_snapshot(
        registry_path=registry_path, runtime_root=runtime_root,
        goal_id=settlement_identity.goal_id, agent_id=settlement_identity.agent_id,
    )
    if not outcomes and not requested_outcome_id:
        return
    by_id = {str(o["id"]): o for o in outcomes if o.get("id")}
    target_ids = [requested_outcome_id] if requested_outcome_id else [
        str(g["outcome_id"]) for g in gaps
        if g.get("kind") == "goal_outcome_uncovered" and g.get("agent_id") == settlement_identity.agent_id and g.get("outcome_id")
    ]
    for oid in dict.fromkeys(target_ids):
        existing = by_id.get(oid)
        if existing and todo_id in [str(tid) for tid in (existing.get("todo_ids") or [])]:
            continue
        refined = refine_goal_outcome(
            registry_path=registry_path, goal_id=settlement_identity.goal_id,
            refinement={"outcome_id": oid, "todo_ids": [todo_id]}, expected_provider_revision=rev,
            operation_id=f"turn-replan-outcome-bind:{settlement_identity.effect_id}:{oid}",
            agent_id=settlement_identity.agent_id, runtime_root=str(runtime_root), execute=True,
        )
        rev = str(refined.get("provider_revision") or rev)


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


def _staged_successor_todo_id(settlement_identity: SettlementIdentity) -> str:
    operation_id = f"turn-replan-successor:{settlement_identity.effect_id}"
    return "todo_" + hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:24]


def _lookup_todo_status(
    *, registry_path: Path, runtime_root_arg: str | None, goal_id: str, todo_id: str,
) -> str | None:
    listed = list_goal_todos(
        registry_path=registry_path, goal_id=goal_id,
        runtime_root_arg=runtime_root_arg,
    )
    match = next((t for t in listed.get("todos") or [] if isinstance(t, Mapping) and t.get("todo_id") == todo_id), None)
    return str(match.get("status") or "") if isinstance(match, Mapping) else None


def defer_staged_replan_successor(
    *, registry_path: Path, runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity, todo_id: str,
) -> dict[str, Any]:
    """Hold a staged replan successor non-runnable until writeback settles."""
    return update_goal_todo(
        registry_path=registry_path,
        runtime_root_arg=runtime_root_arg,
        goal_id=settlement_identity.goal_id,
        todo_id=todo_id,
        role="agent",
        agent_id=settlement_identity.agent_id,
        status="deferred",
        resume_when="resume_at:9999-12-31T23:59:59Z",
        reason="Staged replan successor awaiting writeback settlement.",
        update_operation_id=f"turn-replan-defer:{settlement_identity.effect_id}:{uuid4().hex[:12]}",
    )


def publish_settled_replan_successor(
    *,
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity,
    selected_todo: Mapping[str, Any],
    turn_key: str,
    goal_ref: Mapping[str, object] | None,
    todo_id: str | None = None,
) -> dict[str, Any] | None:
    """Promote a staged deferred successor to runnable open once Turn settlement commits."""
    if not settlement_identity.replan_obligation_id or selected_todo.get("todo_id") or not turn_key:
        return None
    journal = load_turn_journal(
        turn_journal_path(runtime_root, goal_id=settlement_identity.goal_id, turn_key=turn_key)
    )
    if not isinstance(journal, Mapping) or journal.get("status") != "committed":
        return None
    readback = read_heartbeat_settlement(
        runtime_root,
        goal_id=settlement_identity.goal_id,
        agent_id=settlement_identity.agent_id,
        todo_id=settlement_identity.todo_id,
        turn_instance_id=settlement_identity.turn_instance_id,
        replan_obligation_id=settlement_identity.replan_obligation_id,
        registry_path=registry_path,
        goal_ref=goal_ref,
    )
    if (
        readback is None
        or readback.settlement.failure is not None
        or readback.settlement.value is None
        or readback.writeback_run is None
        or readback.writeback_event is None
        or readback.spend_event is None
    ):
        return None
    target_id = todo_id or _staged_successor_todo_id(settlement_identity)
    if _lookup_todo_status(
        registry_path=registry_path, runtime_root_arg=runtime_root_arg,
        goal_id=settlement_identity.goal_id, todo_id=target_id,
    ) != "deferred":
        return None
    return update_goal_todo(
        registry_path=registry_path,
        runtime_root_arg=runtime_root_arg,
        goal_id=settlement_identity.goal_id,
        todo_id=target_id,
        role="agent",
        agent_id=settlement_identity.agent_id,
        status="open",
        clear_resume_when=True,
        reason="Publishing settled replan successor.",
        update_operation_id=f"turn-replan-successor-publish:{settlement_identity.effect_id}",
    )


def materialize_replan_successor_before_refresh(
    plan: Mapping[str, Any], result: Mapping[str, Any], *, registry_path: Path,
    runtime_root: Path, runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity, selected_todo: Mapping[str, Any],
) -> tuple[dict[str, str] | None, dict[str, object] | None]:
    """Idempotently stage replan_successor non-runnable before refresh_state_run."""
    spec = result.get("replan_successor")
    if not settlement_identity.replan_obligation_id or selected_todo or not isinstance(spec, Mapping):
        return None, None
    staged_successor: dict[str, str] | None = None
    try:
        if spec.get("mode") == "create_successor":
            created = _run_successor_add(spec, registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                                       settlement_identity=settlement_identity, dry_run=False, staged_deferred=True)
            todo_id = str(created.get("todo_id") or "")
            if not todo_id:
                return None, {"ok": False, "appended": False, "reason": "replan successor creation omitted todo_id"}
            raw_oid = spec.get("outcome_id")
            outcome_id = str(raw_oid) if isinstance(raw_oid, str) and raw_oid else ""
            if created.get("already_exists") or created.get("status") in {"recovered", "replayed"}:
                if _lookup_todo_status(
                    registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                    goal_id=settlement_identity.goal_id, todo_id=todo_id,
                ) == "open":
                    defer_staged_replan_successor(
                        registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                        settlement_identity=settlement_identity, todo_id=todo_id,
                    )
            staged_successor = {"todo_id": todo_id, **({"outcome_id": outcome_id} if outcome_id else {})}
            _link_successor_to_outcomes(
                registry_path=registry_path, runtime_root=runtime_root, settlement_identity=settlement_identity,
                todo_id=todo_id, requested_outcome_id=outcome_id or None,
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
            _settle_trigger_todos(plan, registry_path=registry_path, runtime_root=runtime_root,
                                  runtime_root_arg=runtime_root_arg, settlement_identity=settlement_identity, dry_run=False)
        return None, None
    except RefreshTaskLeaseUnavailable:
        if staged_successor is not None:
            defer_staged_replan_successor(
                registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                settlement_identity=settlement_identity, todo_id=staged_successor["todo_id"],
            )
        raise
    except (ValueError, LocalCoordinationAuthorityRejection, GoalAcceptanceRejected) as exc:
        if staged_successor is not None:
            defer_staged_replan_successor(
                registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                settlement_identity=settlement_identity, todo_id=staged_successor["todo_id"],
            )
            return None, _rejection_payload(exc, staged_replan_successor={**staged_successor, "status": "deferred"})
        return None, _rejection_payload(exc)
    except EffectRuntimeRemoteError as exc:
        if staged_successor is not None:
            defer_staged_replan_successor(
                registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                settlement_identity=settlement_identity, todo_id=staged_successor["todo_id"],
            )
        if exc.diagnostic_code != "request_error":
            raise
        extra = {"staged_replan_successor": {**staged_successor, "status": "deferred"}} if staged_successor is not None else {}
        return None, _rejection_payload(exc, **extra)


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
    if delta.get("reason_code"):
        return False
    obligation = exc.obligation or {}
    required = delta.get("required_any_of")
    if isinstance(required, list) and "new_runnable_successor" in required:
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
                    if isinstance(spec.get("outcome_id"), str) and spec["outcome_id"]:
                        _, outcomes, _ = _outcome_contract_snapshot(
                            registry_path=registry_path, runtime_root=runtime_root,
                            goal_id=settlement_identity.goal_id, agent_id=settlement_identity.agent_id,
                        )
                        match = next((o for o in outcomes if o.get("id") == spec["outcome_id"]), None)
                        if match is None or match.get("owner_agent_id") != settlement_identity.agent_id:
                            raise ValueError(f"replan_successor outcome_id {spec['outcome_id']!r} is unavailable")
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

from __future__ import annotations

import hashlib
import json
import shlex
import stat
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, nullcontext, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...file_lock import LockAcquireTimeoutError, exclusive_cross_runtime_file_lock, exclusive_mutation_file_lock
from ..agents.agent_scope import AgentScopeFrontierAction
from ..coordination.local_authority import (
    local_authority_is_promoted,
    LOCAL_AUTHORITY_SOURCES,
    LOCAL_COORDINATION_TODO_LIST_TIMEOUT_SECONDS,
)
from ..coordination.shadow_management import (
    require_shadow_primary_write_allowed,
    shadow_maintenance_lock_target,
)
from ..effect_runtime import (
    CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
    effect_runtime_request_scope,
    effect_runtime_result,
)
from ..goals.activation import goal_is_stopped
from ..todos.contract import normalize_todo_claimed_by, normalize_todo_id
from ..work_items.action_selection_contract import (
    action_portfolio_requires_explicit_selection,
)
from ..work_items.task_lease import lease_is_active
from .states import AutomaticTurnPauseCause

if TYPE_CHECKING:
    from .settlement import QuotaSettlementReadback, SettlementIdentity


def native_preparation_workspace(path: Path) -> dict[str, str | int]:
    info = path.stat()
    if not path.is_absolute() or path.resolve(strict=True) != path or not stat.S_ISDIR(info.st_mode):
        raise ValueError("Native execution preparation requires a physical workspace")
    return {"path": str(path), "device": info.st_dev, "inode": info.st_ino}


def native_workspace_digest(workspace: Mapping[str, str | int]) -> str:
    """Keep raw local directory names out of the durable admission receipt."""
    return hashlib.sha256(json.dumps(workspace, sort_keys=True).encode("ascii")).hexdigest()


def _unavailable_facts(*, goal_id: str, todo_id: str, agent_id: str) -> dict[str, Any]:
    return {
        "schema_version": "execution_preparation_facts_v0",
        "goal_id": goal_id,
        "agent_id": agent_id,
        "handoff_mode": "hard_lease",
        "authority_available": False,
        "selected_todo": {"todo_id": todo_id, "status": "open"},
        "leases": [],
    }


@effect_runtime_request_scope()
def project_selected_todo_execution_preparation(
    *,
    runtime_root: str | Path | None,
    goal_id: str,
    selected_todo: Mapping[str, Any],
    agent_id: str | None,
    registry_path: Path | None = None,
    workspace_path: Path | None = None,
    unbound_turn_instance_id: str | None = None,
    unbound_preview: bool = False,
    explicit_selection: bool = False,
) -> dict[str, Any] | None:
    """Read the selected Todo's canonical lease and project one preparation step.

    No lease is acquired here.  ``claim.cli_args`` is an ordinary managed
    claim that a Host may execute before launching the model; the claim remains
    the mutation authority and rechecks current workspace and conflicts.
    """

    todo_id = normalize_todo_id(selected_todo.get("todo_id"))
    safe_agent_id = normalize_todo_claimed_by(agent_id)
    if not todo_id or not safe_agent_id or runtime_root is None:
        return None
    try:
        snapshot = _read_execution_snapshot(
            runtime_root, goal_id, todo_id, workspace_path=workspace_path or Path.cwd(),
        )
        facts = _execution_facts(
            snapshot,
            goal_id,
            todo_id,
            safe_agent_id,
            runtime_root=Path(runtime_root).expanduser().resolve(strict=False),
            registry_path=registry_path,
            projected_status=str(selected_todo.get("status") or "") or None,
        )
    except (OSError, RuntimeError, TypeError, ValueError):
        facts = _unavailable_facts(goal_id=goal_id, todo_id=todo_id, agent_id=safe_agent_id)
    if unbound_preview or unbound_turn_instance_id is not None:
        facts["unbound_turn_instance_id"] = unbound_turn_instance_id
        facts["explicit_selection"] = explicit_selection
    return _project_execution_facts(facts)


def _read_execution_snapshot(
    runtime_root: str | Path, goal_id: str, todo_id: str, *, include_takeover_basis: bool = False,
    progress_after_version: int | None = None,
    workspace_path: Path | None = None,
) -> dict[str, Any] | None:
    response = effect_runtime_result(
        "todo.read",
        {"schema_version": "todo_read_request_v0", "kind": "execution_preparation_source",
         "source": {"runtime_root": str(Path(runtime_root).expanduser().resolve(strict=False)),
                    "goal_id": goal_id,
                    **({"workspace_path": str(workspace_path.absolute())} if workspace_path is not None else {})},
         "todo_id": todo_id, **({"progress_after_version": progress_after_version} if progress_after_version is not None else {}),
         **({"include_takeover_basis": True} if include_takeover_basis else {})},
        timeout=LOCAL_COORDINATION_TODO_LIST_TIMEOUT_SECONDS,
    )
    snapshot = (
        response.get("execution_preparation_source") if isinstance(response, dict)
        and response.get("schema_version") == "todo_read_result_v0" else None
    )
    if (
        not isinstance(snapshot, dict) or snapshot.get("goal_id") != goal_id
        or snapshot.get("todo_id") != todo_id or snapshot.get("source_authority") not in LOCAL_AUTHORITY_SOURCES
        or snapshot.get("decision_read_from_provider") is not True
        or snapshot.get("legacy_fallback_used") is not False
        or not isinstance(snapshot.get("provider_revision"), str) or not snapshot["provider_revision"]
        or not isinstance(snapshot.get("todo"), dict) or snapshot["todo"].get("todo_id") != todo_id
        or not isinstance(snapshot.get("leases"), list)
    ):
        return None
    return snapshot


def _writeback_source_digest(source: Mapping[str, Any]) -> str:
    # Use the entire current Todo and the acceptance digest, never the mutable lease.
    if not isinstance(source.get("todo"), Mapping) or not source.get("acceptance_sha256"):
        raise RefreshTaskLeaseUnavailable("The selected Todo has no current authority snapshot.")
    return hashlib.sha256(json.dumps(source, sort_keys=True, allow_nan=False).encode("ascii")).hexdigest()


def progress_writeback_source(
    runtime_root: Path, goal_id: str, todo_id: str, original_version: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the task, its retry identity and the full per-attempt write fence."""
    from ..todos.summary_item import todo_text_content_revision

    snapshot = _read_execution_snapshot(
        runtime_root, goal_id, todo_id, include_takeover_basis=True, progress_after_version=original_version,
    )
    if not snapshot or not snapshot.get("progress_source_sha256"):
        raise RefreshTaskLeaseUnavailable("The selected Todo has no recovery identity.")
    source = snapshot.get("takeover_basis") or {}
    digest = _writeback_source_digest(source)
    todo = source["todo"]
    row = {**todo, "content_revision": todo_text_content_revision(todo.get("text"))}
    facts = dict(lease=snapshot.get("lease"), lease_active=snapshot.get("lease_active"),
                 progress_source=snapshot["progress_source_sha256"], writeback_source=digest)
    if snapshot.get("acquisition"):
        facts["acquisition_source"] = {
            "progress_source": facts["progress_source"],
            "writeback_source": _writeback_source_digest({**source, "acceptance_sha256": snapshot["acquisition"]}),
        }
    return row, facts


def _execution_facts(
    snapshot: dict[str, Any] | None,
    goal_id: str,
    todo_id: str,
    agent_id: str,
    *,
    runtime_root: Path | None = None,
    registry_path: Path | None = None,
    projected_status: str | None = None,
) -> dict[str, Any]:
    if snapshot is None:
        return _unavailable_facts(goal_id=goal_id, todo_id=todo_id, agent_id=agent_id)
    todo = snapshot["todo"]
    effective_status = todo.get("status")
    if (
        effective_status == "deferred"
        and projected_status == "open"
        and runtime_root is not None
        and registry_path is not None
    ):
        from ..turn_driver.replan_successor_publication import (
            is_settled_unpublished_replan_successor_todo,
        )

        if is_settled_unpublished_replan_successor_todo(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            todo_id=todo_id,
        ):
            effective_status = "open"
    leases = []
    for lease in snapshot["leases"]:
        if not isinstance(lease, dict) or lease.get("todo_id") != todo_id:
            raise ValueError("execution preparation returned a lease for a different Todo")
        status = str(lease.get("status") or "unknown").strip().lower()
        leases.append({
            "status": status if status in {"active", "released"} else "unknown",
            "active": lease_is_active(dict(lease)),
            **({"owner": lease["owner"]} if normalize_todo_claimed_by(lease.get("owner")) else {}),
            "lease_proof": {"idempotency_key": lease.get("idempotency_key"),
                            "expected_version": lease.get("version")},
            "lease_epoch": lease.get("lease_epoch"),
            **({"bound_turn_instance_id": lease["bound_turn_instance_id"]} if "bound_turn_instance_id" in lease else {}),
            **({"workspace_matches": lease["workspace_matches"] is True} if "workspace_matches" in lease else {}),
        })
    return {
        "schema_version": "execution_preparation_facts_v0",
        "goal_id": goal_id,
        "agent_id": agent_id,
        "handoff_mode": str(snapshot.get("handoff_mode") or "hard_lease"),
        "authority_available": True,
        "selected_todo": {
            "todo_id": todo_id,
            "status": effective_status,
            "claimed_by": normalize_todo_claimed_by(todo.get("claimed_by")),
        },
        "leases": leases,
    }


def _project_execution_facts(facts: dict[str, Any]) -> dict[str, Any]:
    result = effect_runtime_result("work_item.execution_preparation.project", facts)
    if not isinstance(result, dict) or result.get("schema_version") != "execution_preparation_v0":
        raise TypeError("typed execution preparation returned an invalid projection")
    claim = result.get("claim")
    if isinstance(claim, dict) and isinstance(claim.get("cli_args"), list):
        claim["command_line"] = shlex.join(["loopx", *map(str, claim["cli_args"]), "--thin"])
    return result


class RefreshTaskLeaseUnavailable(ValueError):
    code = "refresh_task_lease_unavailable"


def _run_administrative_closeout_commit(
    *, operation: str, method: str, result_schema: str, invalid_msg: str,
    registry_path: Path, runtime_root_override: str | None, goal_id: str,
    agent_id: str, todo_id: str | None, replan_obligation_id: str | None,
    turn_instance_id: str, goal_ref: Mapping[str, Any] | None,
    request_body: Mapping[str, Any],
) -> dict[str, Any]:
    """Acquire closeout locks and transport one TS-owned administrative commit."""
    from ...file_lock import cross_runtime_lock_witness
    from ...paths import resolve_runtime_root
    from ..effect_runtime import EffectRuntimeRejected
    from ..goals.first_party_host_admission import FirstPartyHostGoalAdmission
    from ..projects.registry_codec import load_project_registry
    from ..runtime.time import now_local_iso
    from .accounting_admission import quota_accounting_admission
    from .settlement import SettlementIdentity

    reg_path = registry_path.expanduser().resolve()
    registry = load_project_registry(reg_path)
    root = resolve_runtime_root(registry, runtime_root_override, registry_path=reg_path).resolve()
    identity = SettlementIdentity(
        goal_id=goal_id, agent_id=agent_id, todo_id=todo_id,
        replan_obligation_id=replan_obligation_id, turn_instance_id=turn_instance_id,
    ).as_dict()
    admission = FirstPartyHostGoalAdmission.for_plan(
        registry_path=reg_path, goal_id=goal_id, planned_goal_ref=goal_ref, agent_id=agent_id,
    )
    with quota_accounting_admission(
        runtime_root=root, registry_path=reg_path, goal_id=goal_id,
        goal_ref=goal_ref, operation=operation, handoff_legacy_index=True,
    ) as source_admission:
        lifetime = (nullcontext() if source_admission is not None
                    else admission._legacy_lifetime(operation=operation, launch=False))
        with lifetime, ExitStack() as locks:
            targets = [shadow_maintenance_lock_target(root, goal_id), root / "goals" / goal_id / "rollout-event-log.jsonl"]
            for target in targets:
                locks.enter_context(exclusive_cross_runtime_file_lock(target, timeout_seconds=0, operation=operation))
            raw = reg_path.read_bytes()
            witnesses = [cross_runtime_lock_witness(target) for target in targets]
            lifetime_sources: list[dict[str, Any]] = []
            if source_admission is None:
                witnesses.extend([cross_runtime_lock_witness(root / "goals" / goal_id / "runs" / "index.jsonl"),
                                  cross_runtime_lock_witness(reg_path)])
                upstream = admission.legacy_source_admission
                while upstream is not None:
                    src_path = upstream.registry_path
                    lifetime_sources.append({"path": str(src_path), "sha256": hashlib.sha256(src_path.read_bytes()).hexdigest(),
                                             "payload": load_project_registry(src_path)})
                    witnesses.append(cross_runtime_lock_witness(src_path))
                    upstream = upstream.legacy_source_admission
            request = {
                **dict(request_body), "runtime_root": str(root), "identity": identity,
                **({"goal_ref": dict(goal_ref)} if goal_ref is not None else {}),
                **({"source_admission": source_admission} if source_admission is not None else {}),
                "registry_source": {"path": str(reg_path), "sha256": hashlib.sha256(raw).hexdigest(),
                                    "payload": registry, "lifetime_sources": lifetime_sources},
                "locks": witnesses, "observed_at": now_local_iso(timespec="microseconds"),
            }
            try:
                result = effect_runtime_result(method, request, timeout=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS)
            except EffectRuntimeRejected as exc:
                error = RefreshTaskLeaseUnavailable(str(exc))
                error.code = exc.diagnostic_code
                raise error from exc
    if not isinstance(result, dict) or result.get("schema_version") != result_schema:
        raise RuntimeError(invalid_msg)
    return result


def commit_execution_loss_closeout(
    *, registry_path: Path, runtime_root_override: str | None, goal_id: str, agent_id: str,
    todo_id: str, turn_instance_id: str, goal_ref: Mapping[str, Any] | None,
    requested_proof: Mapping[str, Any] | None, progress_observation: Mapping[str, Any] | None,
    delivery_outcome: str | None, delivery_boundary: str | None,
    requested_effects: Mapping[str, Any], dry_run: bool,
) -> dict[str, Any]:
    """Transport one explicit administrative intent; TS owns every verdict/write."""
    from ..work_items.progress_observation import normalize_progress_observation

    progress = normalize_progress_observation(progress_observation, work_item_id=todo_id) if progress_observation is not None else None
    return _run_administrative_closeout_commit(
        operation="execution-loss-closeout", method="quota.execution_loss_closeout.commit",
        result_schema="quota_execution_loss_closeout_result_v0",
        invalid_msg="typed execution-loss closeout returned an invalid result",
        registry_path=registry_path, runtime_root_override=runtime_root_override,
        goal_id=goal_id, agent_id=agent_id, todo_id=todo_id, replan_obligation_id=None,
        turn_instance_id=turn_instance_id, goal_ref=goal_ref,
        request_body={
            "schema_version": "quota_execution_loss_closeout_commit_v0", "execution_loss_closeout": True,
            "dry_run": dry_run, "intent": {"delivery_outcome": delivery_outcome, "delivery_boundary": delivery_boundary, "progress_observation": progress},
            "control_writer_proof": dict(requested_proof) if requested_proof else None, "requested_effects": dict(requested_effects),
        },
    )


def commit_side_effect_free_turn_archival(
    *, registry_path: Path, runtime_root_override: str | None, goal_id: str, agent_id: str,
    turn_instance_id: str, goal_ref: Mapping[str, Any] | None, todo_id: str | None = None,
    replan_obligation_id: str | None = None, trigger: str = "explicit_archive", dry_run: bool = False,
) -> dict[str, Any]:
    """Archive one side-effect-free historical unsettled Turn; TS owns qualification and write."""
    return _run_administrative_closeout_commit(
        operation="side-effect-free-archival", method="quota.side_effect_free_turn_archival.commit",
        result_schema="quota_side_effect_free_turn_archival_result_v0",
        invalid_msg="typed side-effect-free Turn archival returned an invalid result",
        registry_path=registry_path, runtime_root_override=runtime_root_override,
        goal_id=goal_id, agent_id=agent_id, todo_id=todo_id, replan_obligation_id=replan_obligation_id,
        turn_instance_id=turn_instance_id, goal_ref=goal_ref,
        request_body={
            "schema_version": "quota_side_effect_free_turn_archival_commit_v0",
            "archive_unsettled_turn": True, "trigger": trigger, "dry_run": dry_run,
        },
    )


@effect_runtime_request_scope()
def read_active_task_lease_epoch(
    *,
    runtime_root: Path,
    goal_id: str,
    todo_id: str,
    agent_id: str,
    requested_proof: Mapping[str, Any],
) -> int | None:
    """Return the verified current lease epoch for an active resumed execution lease."""
    snapshot = _read_execution_snapshot(runtime_root, goal_id, todo_id)
    if snapshot is None:
        raise RefreshTaskLeaseUnavailable("The selected Todo's execution authority could not be read.")
    if snapshot.get("handoff_mode") != "hard_lease":
        return None
    current = _project_execution_facts(_execution_facts(snapshot, goal_id, todo_id, agent_id))
    if current.get("state") != "ready" or current.get("lease_proof") != dict(requested_proof):
        raise RefreshTaskLeaseUnavailable("The resumed Turn's active task lease could not be verified.")
    epoch = current.get("lease_epoch")
    return int(epoch) if epoch is not None else None


def prepared_lease_receipt_fields(
    proof: Mapping[str, Any], *, lease_epoch: int | None = None,
) -> dict[str, Any]:
    """Serialize the prepared generation without persisting its operation key."""
    return {
        "prepared_lease_key_sha256": hashlib.sha256(proof["idempotency_key"].encode("utf-8")).hexdigest(),
        "prepared_lease_version": proof["expected_version"],
        **({"prepared_lease_epoch": lease_epoch} if lease_epoch is not None else {}),
    }


def quota_prepared_lease_receipt_fields(
    preparation: object, *, todo_id: str | None, selected_todo_id: object,
    agent_id: str | None, delivery_admitted: bool,
) -> dict[str, Any]:
    if (
        todo_id is None or selected_todo_id != todo_id
        or not isinstance(preparation, Mapping)
        or preparation.get("handoff_mode") != "hard_lease"
        or preparation.get("todo_id") != todo_id
        or preparation.get("agent_id") != agent_id
    ):
        return {}
    fields: dict[str, Any] = {"prepared_lease_required": True}
    if delivery_admitted and preparation.get("state") == "ready" and preparation.get("delivery_allowed") is True:
        fields.update(prepared_lease_receipt_fields(
            preparation["lease_proof"], lease_epoch=preparation.get("lease_epoch"),
        ))
    claim_epoch = preparation.get("claim_lease_epoch")
    if preparation.get("state") == "claim_required" and type(claim_epoch) is int and claim_epoch > 0:
        fields["claim_lease_epoch"] = claim_epoch
    return fields


def _clamp_admitted_lease_version(
    fields: dict[str, Any], *, prepared_lease: Mapping[str, Any],
) -> None:
    """Allow same-generation version advances while keeping epoch-pinned fields comparable."""
    admitted_epoch = prepared_lease.get("prepared_lease_epoch")
    admitted_version = prepared_lease.get("prepared_lease_version")
    if (
        isinstance(admitted_epoch, int)
        and not isinstance(admitted_epoch, bool)
        and isinstance(admitted_version, int)
        and not isinstance(admitted_version, bool)
        and fields["prepared_lease_version"] > admitted_version
    ):
        fields["prepared_lease_version"] = admitted_version


def agent_holds_live_hard_lease(
    *, runtime_root: Path, goal_id: str, todo_id: str, agent_id: str,
) -> bool:
    """Whether the agent currently holds the Todo's live hard lease."""
    snapshot = _read_execution_snapshot(runtime_root, goal_id, todo_id)
    if snapshot is None or snapshot.get("handoff_mode") != "hard_lease":
        return False
    current = _project_execution_facts(_execution_facts(snapshot, goal_id, todo_id, agent_id))
    return current.get("state") == "ready"


def active_task_lease_matches_prepared_receipt(
    *,
    runtime_root: Path,
    goal_id: str,
    todo_id: str,
    agent_id: str,
    prepared_lease: Mapping[str, Any] | None,
    allow_same_generation_lease_renewal: bool = True,
    workspace_path: Path | None = None,
) -> bool:
    """Check that the admitted generation still grants live execution."""
    return matching_active_task_lease_preparation(
        runtime_root=runtime_root, goal_id=goal_id, todo_id=todo_id,
        agent_id=agent_id, prepared_lease=prepared_lease,
        allow_same_generation_lease_renewal=allow_same_generation_lease_renewal,
        workspace_path=workspace_path,
    ) is not None


def matching_active_task_lease_preparation(
    *,
    runtime_root: Path,
    goal_id: str,
    todo_id: str,
    agent_id: str,
    prepared_lease: Mapping[str, Any] | None,
    allow_same_generation_lease_renewal: bool = True,
    workspace_path: Path | None = None,
) -> dict[str, Any] | None:
    """Recover the original generation, checking its canonical worktree if supplied."""
    snapshot = (_read_execution_snapshot(runtime_root, goal_id, todo_id, workspace_path=workspace_path)
                if prepared_lease else None)
    if snapshot is None or snapshot.get("handoff_mode") != "hard_lease":
        return None
    current = _project_execution_facts(_execution_facts(snapshot, goal_id, todo_id, agent_id))
    return (
        current
        if prepared_task_lease_proof(
            current,
            prepared_lease,
            allow_same_generation_lease_renewal=allow_same_generation_lease_renewal,
        )
        is not None
        else None
    )


def prepared_task_lease_proof(
    preparation: Mapping[str, Any] | None,
    prepared_lease: Mapping[str, Any] | None,
    *,
    allow_same_generation_lease_renewal: bool = True,
) -> dict[str, Any] | None:
    """Return the current proof only for the original admitted lease generation."""
    if not prepared_lease or not preparation or preparation.get("state") != "ready":
        return None
    proof = preparation.get("lease_proof")
    if not isinstance(proof, Mapping):
        return None
    epoch = preparation.get("lease_epoch") if "prepared_lease_epoch" in prepared_lease else None
    observed = prepared_lease_receipt_fields(proof, lease_epoch=epoch)
    if allow_same_generation_lease_renewal:
        _clamp_admitted_lease_version(observed, prepared_lease=prepared_lease)
    return dict(proof) if observed == prepared_lease else None


@contextmanager
def guard_prepared_heartbeat_lease(
    *, runtime_root: Path, goal_id: str, todo_id: str | None, agent_id: str | None,
    receipt_details: Mapping[str, Any],
) -> Iterator[Callable[[], None] | None]:
    """Keep the prepared lease current through publication of its guard."""
    if not todo_id or not agent_id or not receipt_details.get("prepared_lease_key_sha256"):
        yield None
        return

    prepared = {
        key: receipt_details[key]
        for key in ("prepared_lease_key_sha256", "prepared_lease_version", "prepared_lease_epoch")
        if key in receipt_details
    }

    def _verify_prepared_lease() -> None:
        try:
            require_shadow_primary_write_allowed(runtime_root, goal_id)
            current = active_task_lease_matches_prepared_receipt(
                runtime_root=runtime_root, goal_id=goal_id, todo_id=todo_id, agent_id=agent_id,
                prepared_lease=prepared, allow_same_generation_lease_renewal=False,
            )
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise RefreshTaskLeaseUnavailable("Prepared execution authority could not be rechecked.") from exc
        if not current:
            raise RefreshTaskLeaseUnavailable("Prepared execution lease changed before guard publication.")

    # Steward adoption takes the journal before transferring a claim. Never
    # hold the writer while waiting for that journal or scanning its history.
    with effect_runtime_request_scope(), ExitStack() as guards:
        locked = False

        def check_at_commit() -> None:
            nonlocal locked
            if not locked:
                guards.enter_context(exclusive_mutation_file_lock(
                    shadow_maintenance_lock_target(runtime_root, goal_id),
                    timeout_seconds=0,
                    operation="heartbeat-prepared-lease-commit",
                ))
                locked = True
            _verify_prepared_lease()

        yield check_at_commit
        # A matching journal entry skips the append precondition. Recheck
        # authority before returning the winning receipt in that race too.
        if not locked:
            check_at_commit()


def _recovery_lease_bound(
    *,
    prepared_lease: Mapping[str, Any] | None,
    requested_proof: Mapping[str, Any] | None,
    current_proof: Mapping[str, Any] | None,
    settlement: QuotaSettlementReadback,
    todo_id: str,
    agent_id: str,
    validation_recovery_turn_instance_id: str | None,
) -> bool:
    """Verify retired `.validation-recovery.` or `.admission-retry` lease ownership for a resumed completion."""
    if (
        not validation_recovery_turn_instance_id
        or prepared_lease is None
        or requested_proof is None
        or current_proof is None
        or not isinstance(settlement.completion_event, Mapping)
    ):
        return False
    requested_key = str(requested_proof.get("idempotency_key") or "")
    current_key = str(current_proof.get("idempotency_key") or "")
    completion = settlement.completion_event
    if (
        completion.get("event_kind") != "todo_complete"
        or completion.get("todo_id") != todo_id
        or completion.get("agent_id") != agent_id
        or completion.get("run_id") != validation_recovery_turn_instance_id
    ):
        return False
    recovery_bases = tuple(
        dict.fromkeys(base for base in (validation_recovery_turn_instance_id, requested_key) if base)
    )
    if not any(
        current_key == f"{base}.admission-retry"
        or current_key.startswith((f"{base}.validation-recovery.", f"{base}.admission-retry."))
        for base in recovery_bases
    ):
        return False
    admitted_epoch = prepared_lease.get("prepared_lease_epoch")
    admitted_fields = prepared_lease_receipt_fields(
        requested_proof,
        lease_epoch=(
            admitted_epoch
            if isinstance(admitted_epoch, int) and not isinstance(admitted_epoch, bool)
            else None
        ),
    )
    _clamp_admitted_lease_version(admitted_fields, prepared_lease=prepared_lease)
    return prepared_lease == admitted_fields


_NON_NORMAL_REPAIR_INTERACTION_MODES = frozenset({
    "control_plane_self_repair", "boundary_projection_repair",
    "capability_bridge_repair", "outcome_floor_recovery",
})


def _non_delivery_guard_bound(
    *, settlement: QuotaSettlementReadback, current: Mapping[str, Any],
    current_proof: Mapping[str, Any] | None, requested_proof: Mapping[str, Any] | None,
) -> bool:
    """Allow writeback for todo-bound replan or non-normal repair guards omitted from execution_preparation."""
    if current.get("state") not in {"ready", "claim_required"}:
        return False
    if requested_proof is not None and (current_proof is None or requested_proof != current_proof):
        return False
    guard, receipt = settlement.semantic_replan_guard, settlement.heartbeat_receipt
    details = receipt.get("details") if isinstance(receipt, Mapping) else None
    if not isinstance(receipt, Mapping) or not isinstance(details, Mapping):
        return False
    if (
        isinstance(guard, Mapping) and guard.get("scope") == "turn_guard"
        and isinstance(guard.get("selected_obligation_id"), str) and bool(guard.get("selected_obligation_id"))
        and receipt.get("status") == "autonomous_replan_required" and details.get("delivery_allowed") is not True
    ):
        return True
    return (
        details.get("closeout_required") is True and details.get("delivery_allowed") is True
        and details.get("interaction_mode") in _NON_NORMAL_REPAIR_INTERACTION_MODES
    )


def _hard_lease_execution_bound(
    *,
    snapshot: Mapping[str, Any],
    goal_id: str,
    todo_id: str,
    agent_id: str,
    requested_proof: dict[str, Any] | None,
    settlement: QuotaSettlementReadback,
    allow_same_generation_lease_renewal: bool,
    validation_recovery_turn_instance_id: str | None,
) -> bool:
    """Check whether hard-lease execution or recovery authority binds this writeback."""
    prepared_lease = settlement.prepared_lease
    prepared_required = settlement.prepared_lease_required or prepared_lease is not None
    todo_status = snapshot["todo"].get("status")
    if (
        todo_status == "done" and settlement.successor_supersede_writeback
        and not prepared_required and requested_proof is None
    ):
        return True
    todo_open = todo_status == "open"
    facts = _execution_facts(dict(snapshot), goal_id, todo_id, agent_id)
    current = _project_execution_facts({**facts, "include_retired_lease_for_writeback": not todo_open})
    current_proof = (
        current.get("lease_proof") if current.get("state") == "ready" else current.get("retired_lease_proof")
    )
    if not (todo_open or prepared_required):
        # Older admitted closeouts may predate persisted lease readiness.
        # Their retired holder still has to match the original binding.
        admission = settlement.native_child_admission or {}
        return (
            current_proof is not None
            and admission.get("report_permission") in {"new_operation", "existing_operation_only"}
            and (requested_proof is None or requested_proof == current_proof)
        )
    # Legacy prepared receipts can prove their exact version, but cannot
    # advance to a later version without a recorded generation.
    lease_epoch = (
        current.get("lease_epoch") if prepared_lease and "prepared_lease_epoch" in prepared_lease else None
    )
    # Recovery can read the retired proof from the same locked
    # snapshot, including a renewal within the admitted generation.
    proof = current_proof if not todo_open and requested_proof is None else requested_proof
    admitted_version = prepared_lease.get("prepared_lease_version") if prepared_lease else None
    if (
        allow_same_generation_lease_renewal
        and lease_epoch is not None
        and requested_proof is not None
        and current_proof is not None
        and current_proof.get("idempotency_key") == requested_proof.get("idempotency_key")
        and isinstance(current_proof.get("expected_version"), int)
        and not isinstance(current_proof.get("expected_version"), bool)
        and isinstance(requested_proof.get("expected_version"), int)
        and not isinstance(requested_proof.get("expected_version"), bool)
        and type(admitted_version) is int
        and current_proof["expected_version"] >= requested_proof["expected_version"] >= admitted_version
    ):
        proof = current_proof
    if prepared_lease is not None and proof is not None and proof == current_proof:
        observed = prepared_lease_receipt_fields(proof, lease_epoch=lease_epoch)
        _clamp_admitted_lease_version(observed, prepared_lease=prepared_lease)
        if prepared_lease == observed:
            return True
    if snapshot["todo"].get("status") == "done" and prepared_lease is None:
        if settlement.claim_lease_epoch is not None:
            # A claim-only receipt covers the admitted generation and this Turn's
            # canonical completion. Later lease generations need their own proof.
            return (
                current_proof is not None
                and current.get("lease_epoch") == settlement.claim_lease_epoch
                and settlement.completion_event is not None
            )
        if settlement.legacy_claim_only_admission:
            # Older claim-only receipts did not record claim_lease_epoch, but
            # settlement still requires this agent's retired lease and this
            # Turn's canonical completion event.
            return (
                current_proof is not None
                and settlement.completion_event is not None
            )
        return False
    if not todo_open and _recovery_lease_bound(
        prepared_lease=prepared_lease, requested_proof=requested_proof, current_proof=current_proof,
        settlement=settlement, todo_id=todo_id, agent_id=agent_id,
        validation_recovery_turn_instance_id=validation_recovery_turn_instance_id,
    ):
        return True
    return not prepared_required and prepared_lease is None and _non_delivery_guard_bound(
        settlement=settlement, current=current, current_proof=current_proof, requested_proof=requested_proof,
    )


def _todo_superseded_for_turn(
    settlement: QuotaSettlementReadback, *, todo_id: str, agent_id: str,
) -> bool:
    """Return True when the exact Turn's todo_supersede receipt already closed the Todo."""
    supersede = settlement.supersede_event
    settlement_turn_id = (
        settlement.identity.value.turn_instance_id if settlement.identity.value is not None else None
    )
    return (
        isinstance(supersede, Mapping)
        and supersede.get("event_kind") == "todo_supersede"
        and supersede.get("status") == "done"
        and supersede.get("todo_id") == todo_id
        and supersede.get("agent_id") == agent_id
        and (settlement_turn_id is None or supersede.get("run_id") == settlement_turn_id)
    )


def check_waiting_execution(
    *, runtime_root: Path, registry_path: Path, goal_id: str, agent_id: str,
    todo_id: str, turn_instance_id: str, requested_proof: Mapping[str, Any],
    allow_same_generation_lease_renewal: bool,
) -> None:
    """Cancel a stale first write only. Never authorize a write from a poll."""
    from .settlement import SettlementIdentity, read_heartbeat_settlement

    snapshot = _read_execution_snapshot(runtime_root, goal_id, todo_id)
    if not snapshot or snapshot["todo"].get("status") != "open" or snapshot.get("handoff_mode") != "hard_lease":
        return
    current = _project_execution_facts(_execution_facts(snapshot, goal_id, todo_id, agent_id))
    if current.get("state") == "ready" and current.get("lease_proof") == requested_proof:
        return
    # A previous attempt can already have committed. Only inspect the ledger
    # when the requested proof changed, and leave all replay to locked admission.
    prior = read_heartbeat_settlement(
        runtime_root, registry_path=registry_path, goal_id=goal_id,
        agent_id=agent_id, todo_id=todo_id, turn_instance_id=turn_instance_id, include_record_bodies=False,
    )
    if not prior or not prior.pending_writeback_for(SettlementIdentity(goal_id, agent_id, todo_id, turn_instance_id)):
        return
    if not _hard_lease_execution_bound(
        snapshot=snapshot, goal_id=goal_id, agent_id=agent_id, todo_id=todo_id,
        requested_proof=dict(requested_proof), settlement=prior,
        allow_same_generation_lease_renewal=allow_same_generation_lease_renewal,
        validation_recovery_turn_instance_id=None,
    ):
        raise RefreshTaskLeaseUnavailable("Execution lease changed while waiting for Turn writeback.")


class WritebackLockBusy(LockAcquireTimeoutError):
    """A pending writeback lost a nonblocking acquisition before any append."""

    def __init__(self, error: LockAcquireTimeoutError, identity: SettlementIdentity,
                 wait_lock: Callable[[], AbstractContextManager[Path]]):
        super().__init__(incident=error.incident, incident_recorded=error.incident_recorded,
                         incident_channel=error.incident_channel)
        self.identity = identity
        self._wait_lock = wait_lock

    def wait_for_release(self) -> None:
        # Outside accounting admission. Never hold this lock into the next read.
        with self._wait_lock():
            pass


def _enter_writeback_lock(
    locks: ExitStack, settlement: QuotaSettlementReadback,
    acquire: Callable[..., AbstractContextManager[Path]], target: Path, operation: str,
) -> None:
    # Other writers can acquire these locks before the run index. Never wait
    # in reverse order. Only acquisition, not the guarded body, is retryable.
    try:
        locks.enter_context(acquire(target, timeout_seconds=0, operation=operation))
    except LockAcquireTimeoutError as error:
        identity = settlement.identity.value
        if identity is None or not settlement.pending_writeback_for(identity):
            raise
        # Once outside the index, allow a canonical writer to finish. The
        # generic mutation wait can expire during a single launch recheck.
        def wait_lock() -> AbstractContextManager[Path]:
            return acquire(target, operation=operation, timeout_seconds=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS)

        raise WritebackLockBusy(error, identity, wait_lock) from error


@contextmanager
def guard_first_writeback_execution(
    *, runtime_root: Path, registry_path: Path, goal_id: str,
    todo_id: str, agent_id: str, requested_proof: dict[str, Any] | None,
    settlement: QuotaSettlementReadback,
    locked_goal: dict[str, Any] | None,
    allow_same_generation_lease_renewal: bool = False,
    validation_recovery_turn_instance_id: str | None = None,
    expected_writeback_source: str | None = None,
) -> Iterator[None]:
    with effect_runtime_request_scope():
        if expected_writeback_source is not None and requested_proof is None:
            raise RefreshTaskLeaseUnavailable("Resumed progress requires its active execution lease.")
        prepared_lease = settlement.prepared_lease
        prepared_required = settlement.prepared_lease_required or prepared_lease is not None
        if (requested_proof is None and not prepared_required
                and not local_authority_is_promoted(runtime_root=runtime_root, goal_id=goal_id)):
            yield
            return

        # The typed receipt owner positively admits a non-delivery planning review.
        # A selected Todo supplies context; it is not business execution. Explicit
        # or previously prepared execution proofs retain the original lease gate.
        planning_only = (getattr(settlement, "replan_execution_pending", False)
                         and not prepared_required and requested_proof is None)

        with ExitStack() as locks:
            _enter_writeback_lock(
                locks, settlement, exclusive_mutation_file_lock,
                shadow_maintenance_lock_target(runtime_root, goal_id), "refresh-state-execution",
            )
            require_shadow_primary_write_allowed(runtime_root, goal_id)
            snapshot = None
            if not planning_only:
                snapshot = _read_execution_snapshot(
                    runtime_root, goal_id, todo_id,
                    include_takeover_basis=expected_writeback_source is not None,
                )
                if snapshot is None:
                    raise RefreshTaskLeaseUnavailable("The selected Todo's execution authority could not be read.")
                if expected_writeback_source is not None and (
                    snapshot.get("handoff_mode") != "hard_lease" or snapshot["todo"].get("status") != "open"
                    or snapshot["todo"].get("claimed_by") != agent_id
                    or _writeback_source_digest(snapshot.get("takeover_basis") or {}) != expected_writeback_source
                ):
                    raise RefreshTaskLeaseUnavailable("The selected Todo or acceptance changed before progress writeback.")
                if prepared_required and snapshot.get("handoff_mode") != "hard_lease":
                    raise RefreshTaskLeaseUnavailable("The Todo's original hard-lease authority is unavailable.")
                if snapshot.get("handoff_mode") == "hard_lease":
                    if not _hard_lease_execution_bound(
                        snapshot=snapshot, goal_id=goal_id, todo_id=todo_id, agent_id=agent_id,
                        requested_proof=requested_proof, settlement=settlement,
                        allow_same_generation_lease_renewal=allow_same_generation_lease_renewal,
                        validation_recovery_turn_instance_id=validation_recovery_turn_instance_id,
                    ):
                        raise RefreshTaskLeaseUnavailable(
                            "The original writeback needs a current task lease recorded for this Turn. "
                            "Read the same Todo and Turn through its current guard before retrying."
                        )
                    if (
                        snapshot["todo"].get("status") == "done"
                        and prepared_required
                        and settlement.completion_event is None
                        and not _todo_superseded_for_turn(settlement, todo_id=todo_id, agent_id=agent_id)
                    ):
                        raise RefreshTaskLeaseUnavailable("The completed Todo is missing this Turn's completion receipt.")
            # Stop governs the Goal, independently of the Todo claim mode.
            goal = locked_goal
            if goal is None:
                from ..work_items.recommendation_source_io import load_recommendation_source_goal

                source, _ = load_recommendation_source_goal(registry_path, goal_id)
                invoked = registry_path.resolve()
                for registry in dict.fromkeys((source, invoked)):
                    _enter_writeback_lock(
                        locks, settlement, exclusive_cross_runtime_file_lock, registry, "refresh-state-registry",
                    )
                current_source, goal = load_recommendation_source_goal(registry_path, goal_id)
                if current_source != source or goal is None:
                    raise RefreshTaskLeaseUnavailable("The Goal source changed before this writeback committed.")
            if goal_is_stopped(goal):
                error = RefreshTaskLeaseUnavailable("The Goal was stopped before this writeback committed.")
                error.code = AutomaticTurnPauseCause.GOAL_STOPPED.value
                raise error
            yield


def apply_selected_todo_execution_preparation(
    payload: dict[str, Any],
    *,
    runtime_root: str | Path | None,
    goal_id: str,
    agent_id: str | None,
    workspace_path: Path | None = None,
    obligation: dict[str, Any] | None = None,
    recommendation: dict[str, Any] | None = None,
    receipt_bound: bool = False,
    unbound_turn_instance_id: str | None = None,
    unbound_preview: bool = False,
    explicit_selection: bool = False,
) -> None:
    selected = payload.get("selected_todo")
    fallback = payload.get("scoped_user_gate_fallback")
    fallback_selected = (
        fallback.get("selected_executable")
        if isinstance(fallback, Mapping)
        else None
    )
    scoped_fallback_admitted = (
        isinstance(fallback, Mapping)
        and obligation is not None
        and obligation.get("delivery_allowed") is True
        and payload.get("effective_action")
        != AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED.value
        and (
            not isinstance(fallback_selected, Mapping)
            or fallback_selected.get("fallback_kind") != "deferred_successor_replan"
        )
    )
    if (
        not isinstance(selected, dict)
        or payload.get("should_run") is not True
        # Planning and recovery can retain a Todo without authorizing its
        # business execution. Preserve their existing typed route, while still
        # preparing scoped user-gate fallback work whose delivery is admitted.
        or (
            payload.get("normal_delivery_allowed") is not True
            and not scoped_fallback_admitted
        )
        or action_portfolio_requires_explicit_selection(payload)
    ):
        return
    # Consume the same explicit non-delivery fact as the typed interaction
    # owner. Planning/control-plane work does not execute the selected Todo;
    # its lifecycle or lease cannot replace that original operation. Omitted
    # facts retain the existing preparation checks for ordinary delivery.
    if obligation is not None and obligation.get("delivery_allowed") is False:
        return
    raw_registry = payload.get("registry")
    preparation = project_selected_todo_execution_preparation(
        runtime_root=runtime_root,
        goal_id=goal_id,
        selected_todo=selected,
        agent_id=agent_id,
        registry_path=Path(raw_registry) if isinstance(raw_registry, str) and raw_registry else None,
        workspace_path=workspace_path,
        unbound_turn_instance_id=unbound_turn_instance_id,
        unbound_preview=unbound_preview,
        explicit_selection=explicit_selection,
    )
    # Existing receipt-bound recovery predates this projection and may be
    # reconstructed without canonical lease authority in synthetic/legacy
    # environments. Preserve that recovery path, while a Host that just ran a
    # projected claim still requires the explicit `ready` postcondition before
    # launching work. Available authority continues to surface conflicts and
    # stale leases for the same bound Todo.
    if receipt_bound and (
        preparation is None
        or preparation.get("state") == "authority_unavailable"
    ):
        return
    if preparation is None or preparation.get("state") == "not_required":
        return
    payload["execution_preparation"] = preparation
    state = preparation.get("state")
    if state == "ready":
        return
    payload["normal_delivery_allowed"] = False
    if obligation is not None:
        obligation["delivery_allowed"] = False
    reason = str(preparation.get("reason") or "Selected Todo execution is not prepared.")
    payload["reason"] = reason
    if recommendation is not None:
        recommendation["reason"] = reason
    if state == "claim_required":
        selected["claim_required_before_work"] = True
        payload["actionable_by_codex"] = True
        if obligation is not None:
            obligation["must_attempt_work"] = True
            obligation["reason"] = reason
        command = (preparation.get("claim") or {}).get("command_line")
        if isinstance(command, str):
            payload["recommended_action"] = command
    else:
        payload["should_run"] = False
        payload["actionable_by_codex"] = False
        if obligation is not None:
            obligation["must_attempt_work"] = False


def attach_interaction_execution_preparation(
    contract: dict[str, Any], payload: dict[str, Any],
) -> None:
    preparation = payload.get("execution_preparation")
    if not isinstance(preparation, dict):
        return
    contract["agent_channel"]["execution_preparation"] = preparation
    contract["cli_channel"]["execution_preparation"] = preparation
    state = preparation.get("state")
    if state == "ready":
        return
    reason = str(preparation.get("reason") or "Selected Todo execution is not prepared.")
    contract["agent_channel"]["delivery_allowed"] = False
    contract["agent_channel"]["primary_action"] = reason
    if state != "claim_required":
        return
    claim = preparation.get("claim")
    command = claim.get("command_line") if isinstance(claim, dict) else None
    if isinstance(command, str) and command:
        contract["agent_channel"]["must_attempt"] = True
        contract["agent_channel"]["quiet_noop_allowed"] = False
        contract["agent_channel"]["primary_action"] = (
            f"Run the atomic execution preparation action: {command}"
        )
        contract["cli_channel"]["next_cli_actions"] = [command]
        for key in (
            "settlement_plan", "quota_spend_source", "replan_settlement_contract",
        ):
            contract["cli_channel"].pop(key, None)

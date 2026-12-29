from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ...file_lock import exclusive_cross_runtime_file_lock
from ..coordination.shadow_management import (
    runtime_artifact_lock_target,
    shadow_maintenance_lock_target,
)
from ..effect_program import SettlementIdentity
from ..effect_runtime import (
    EffectRuntimeConflict,
    EffectRuntimeRejected,
    effect_runtime_result,
)
from ..runtime.time import now_local_iso
from ..todos.contract import normalize_todo_claimed_by
from .accounting_admission import quota_accounting_admission
from .decision_summary import compact_quota_decision, quota_decision_agent_id
from .error_codes import QuotaRunIndexConflict
from .spend_sources import DEFAULT_SLOT_SPEND_SOURCE


QUOTA_SPEND_COMMIT_REQUEST_SCHEMA = "loopx_quota_spend_commit_request_v0"
QUOTA_SPEND_COMMIT_RESULT_SCHEMA = "loopx_quota_spend_commit_result_v0"


def quota_spend_index_digest(index_path: Path) -> str | None:
    try:
        with index_path.open("rb") as handle:
            return f"sha256:{hashlib.file_digest(handle, 'sha256').hexdigest()}"
    except FileNotFoundError:
        return None


def spend_preview_basis(
    status_payload: Mapping[str, object], goal_id: str, registry_path: Path | None,
    goal_ref: Mapping[str, object] | None,
) -> dict[str, object]:
    """Retain the owner of the observed allowance, even if the index is empty."""
    from ..goals.turn_publication import publication_constraints
    from ..runtime.run_history import goal_status_row

    basis: dict[str, object] = {}
    goal = goal_status_row(status_payload, goal_id)
    if goal is None or "index_digest" not in goal:
        return basis
    digest = goal.get("index_digest")
    if digest is not None and not isinstance(digest, str):
        raise ValueError("quota status index digest must be a string or null")
    basis["expected_index_digest"] = digest
    if registry_path is not None and goal_ref is None:
        if "goal_lifetime_id" in goal:
            basis["goal_lifetime_id"] = goal["goal_lifetime_id"]
        if not publication_constraints():
            basis["expected_goal_generation"] = goal.get("goal_authority_generation", 0)
    return basis


def _quota_spend_commit_request(
    preview: Mapping[str, Any],
    *,
    source: str,
    generated_at: str,
    execute: bool,
    runtime_root: Path | None,
    expected_index_digest: str | None,
    goal_ref: Mapping[str, Any] | None = None,
    source_admission: Mapping[str, Any] | None = None,
    registry_path: Path | None = None,
    verify_only: bool = False,
) -> dict[str, Any]:
    # Import lazily because runtime loads history, whose quota compatibility
    # surface re-exports this module during package initialization.
    from ...runtime import validate_goal_id_path_segment

    raw_before = preview.get("before")
    before = raw_before if isinstance(raw_before, dict) else {}
    raw_after = preview.get("after")
    after = raw_after if isinstance(raw_after, dict) else {}
    goal_id = validate_goal_id_path_segment(
        str(preview.get("goal_id") or "").strip()
    )
    resolved_agent_id = (
        normalize_todo_claimed_by(preview.get("agent_id"))
        or quota_decision_agent_id(before)
    )
    request_preview = dict(preview)
    request_preview.pop("expected_index_digest", None)
    lifetime = request_preview.pop("goal_lifetime_id", None)
    generation = request_preview.pop("expected_goal_generation", 0)
    request_preview["after_recommended_action"] = after.get("recommended_action")
    request = {
        "schema_version": QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
        "runtime_root": str(runtime_root) if runtime_root is not None else None,
        "goal_id": goal_id,
        "source": source,
        "generated_at": generated_at,
        "execute": execute,
        "expected_index_digest": expected_index_digest,
        "preview": request_preview,
        "before": compact_quota_decision(before),
        "after": compact_quota_decision(after),
        "resolved_agent_id": resolved_agent_id,
    }
    if goal_ref is not None:
        request["goal_ref"] = dict(goal_ref)
    elif execute:
        from ..goals.first_party_host_admission import FirstPartyHostRuntimeRejected, legacy_quota_owner
        from ..goals.turn_publication import publication_constraints

        owner, current = legacy_quota_owner(registry_path, goal_id)
        if lifetime != owner:
            raise ValueError("quota spend preview belongs to a different Goal lifetime")
        # Check new standalone work. The Turn publisher checks its own grant.
        standalone = "expected_goal_generation" in preview or not publication_constraints()
        if not verify_only and standalone and (type(generation) is not int or generation != current):
            raise FirstPartyHostRuntimeRejected("stale_goal_authority")
        if owner:
            request["goal_lifetime_id"] = owner
    if verify_only:
        request["operation"] = "verify_committed"
    if source_admission is not None:
        request["source_admission"] = dict(source_admission)
    return request


def _quota_spend_commit_result(
    preview: Mapping[str, Any],
    *,
    source: str,
    generated_at: str | None,
    execute: bool,
    runtime_root: Path | None,
    expected_index_digest: str | None,
    registry_path: Path | None = None,
    settlement_identity: SettlementIdentity | None = None,
    goal_ref: Mapping[str, Any] | None = None,
    source_admission: Mapping[str, Any] | None = None,
    verify_only: bool = False,
) -> Mapping[str, Any] | None:
    params = _quota_spend_commit_request(
        preview,
        source=source,
        generated_at=generated_at or now_local_iso(),
        execute=execute,
        runtime_root=runtime_root,
        expected_index_digest=expected_index_digest,
        goal_ref=goal_ref,
        source_admission=source_admission,
        registry_path=registry_path,
        verify_only=verify_only,
    )
    try:
        # The complete preview participates in the durable request digest. Keep
        # it intact when wide decision context exceeds the inline wire budget.
        result = effect_runtime_result(
            "quota.spend.commit", params, large_local_snapshot=True,
        )
    except EffectRuntimeConflict as exc:
        if not verify_only and exc.diagnostic_code == QuotaRunIndexConflict.reason_code:
            raise QuotaRunIndexConflict(str(exc), settlement_identity=settlement_identity) from None
        raise ValueError(str(exc)) from None
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if (
        not isinstance(result, Mapping)
        or result.get("schema_version") != QUOTA_SPEND_COMMIT_RESULT_SCHEMA
    ):
        if verify_only:
            return None
        raise RuntimeError("TypeScript quota spend commit result shape mismatch")
    if result.get("status") == "conflict":
        reason = str(result.get("reason") or "quota spend commit conflict")
        if not verify_only and result.get("reason_code") == QuotaRunIndexConflict.reason_code:
            raise QuotaRunIndexConflict(reason, settlement_identity=settlement_identity)
        raise ValueError(reason)
    return result


def replay_quota_spend_by_effect_ref(
    runtime_root: Path,
    *,
    goal_id: str,
    effect_ref: str,
    agent_id: str | None,
    read_only: bool = False,
    spend_request: Mapping[str, object] | None = None,
    registry_path: Path | None = None,
    goal_ref: Mapping[str, Any] | None = None,
    status_payload: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    """Ask the native quota transaction to validate an effect replay."""

    from ...runtime import validate_goal_id_path_segment

    safe_goal_id = validate_goal_id_path_segment(str(goal_id or "").strip())
    normalized_effect_ref = str(effect_ref or "").strip()
    if not normalized_effect_ref:
        return {
            "ok": False,
            "appended": False,
            "replay_found": False,
            "reason": "effect_ref must be a non-empty string",
        }
    with quota_accounting_admission(
        runtime_root=runtime_root,
        registry_path=registry_path,
        goal_id=safe_goal_id,
        goal_ref=goal_ref,
        operation="quota_spend_replay",
        lock_legacy_index=False,
    ) as source_admission:
        request: dict[str, Any] = {
            "schema_version": QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
            "operation": "replay",
            "spend_request": spend_request,
            "runtime_root": str(runtime_root.expanduser()),
            "goal_id": safe_goal_id,
            "effect_id": normalized_effect_ref,
            "resolved_agent_id": normalize_todo_claimed_by(agent_id),
            "read_only": read_only,
        }
        if goal_ref is not None:
            request["goal_ref"] = dict(goal_ref)
        else:
            from ..goals.first_party_host_admission import legacy_lifetime_fields
            from ..runtime.run_history import goal_status_row

            owner = legacy_lifetime_fields(registry_path, safe_goal_id)
            if registry_path is not None and status_payload is not None:
                observed = goal_status_row(status_payload, safe_goal_id)
                if observed is None or observed.get("goal_lifetime_id") != owner.get("goal_lifetime_id"):
                    raise ValueError("quota spend preview belongs to a different Goal lifetime")
            request.update(owner)
        if source_admission is not None:
            request["source_admission"] = dict(source_admission)
        try:
            result = effect_runtime_result("quota.spend.commit", request)
        except (EffectRuntimeConflict, EffectRuntimeRejected) as exc:
            raise ValueError(str(exc)) from None
    if not isinstance(result, Mapping) or result.get("schema_version") != QUOTA_SPEND_COMMIT_RESULT_SCHEMA:
        raise RuntimeError("TypeScript quota spend replay result shape mismatch")
    payload = result.get("payload")
    if not isinstance(payload, Mapping):
        raise RuntimeError("TypeScript quota spend replay omitted its payload")
    return dict(payload)


def build_quota_slot_spend_event(
    preview: dict[str, Any],
    *,
    self_repair_spend_actions: set[str] | frozenset[str] | None = None,
    source: str = DEFAULT_SLOT_SPEND_SOURCE,
    generated_at: str | None = None,
) -> dict[str, Any]:
    # The argument remains source-compatible while the canonical action set is
    # now owned by the typed transaction.
    del self_repair_spend_actions
    result = _quota_spend_commit_result(
        preview,
        source=source,
        generated_at=generated_at,
        execute=False,
        runtime_root=None,
        expected_index_digest=None,
    )
    record = result.get("record") if result is not None else None
    if not isinstance(record, Mapping):
        raise RuntimeError("TypeScript quota spend preview omitted its record")
    return dict(record)


def record_quota_slot_spend_from_preview(
    preview: dict[str, Any],
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    execute: bool = False,
    source: str = DEFAULT_SLOT_SPEND_SOURCE,
    registry_path: Path | None = None,
    settlement_identity: SettlementIdentity | None = None,
    goal_ref: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if not preview.get("ok"):
        return preview
    from ...runtime import validate_goal_id_path_segment

    safe_goal_id = validate_goal_id_path_segment(str(goal_id or ""))
    preview_goal_id = validate_goal_id_path_segment(
        str(preview.get("goal_id") or safe_goal_id)
    )
    if preview_goal_id != safe_goal_id:
        raise ValueError("quota spend preview goal_id does not match commit goal_id")
    raw_runtime_root = status_payload.get("runtime_root")
    if not raw_runtime_root:
        raise ValueError("status payload does not include runtime_root")
    runtime_root = Path(str(raw_runtime_root)).expanduser()
    if execute and "expected_index_digest" not in preview:
        raise ValueError("quota spend preview does not include its index basis")
    expected_index_digest = preview.get("expected_index_digest")
    if expected_index_digest is not None and not isinstance(
        expected_index_digest, str
    ):
        raise ValueError("quota spend preview index basis must be a string or null")
    if execute:
        resolved_runtime_root = runtime_root.resolve()
        artifact_target = runtime_artifact_lock_target(
            resolved_runtime_root,
            safe_goal_id,
        )
        maintenance_target = shadow_maintenance_lock_target(
            resolved_runtime_root,
            safe_goal_id,
        )

        def commit(source_admission: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
            return _quota_spend_commit_result(
                preview,
                source=source,
                generated_at=None,
                registry_path=registry_path,
                execute=True,
                runtime_root=runtime_root,
                expected_index_digest=expected_index_digest,
                settlement_identity=settlement_identity,
                goal_ref=goal_ref,
                source_admission=source_admission,
            )

        with exclusive_cross_runtime_file_lock(
            artifact_target,
            operation="quota_spend_runtime_artifact_guard",
        ):
            # Legacy commits have no source-lifetime guard, so maintenance must
            # precede their index lock. Exact commits retain index -> source -> M.
            if goal_ref is None:
                with exclusive_cross_runtime_file_lock(
                    maintenance_target,
                    operation="quota_spend_runtime_artifact_commit",
                ):
                    with quota_accounting_admission(
                        runtime_root=runtime_root,
                        registry_path=registry_path,
                        goal_id=safe_goal_id,
                        goal_ref=None,
                        operation="quota_spend_commit",
                    ) as source_admission:
                        result = commit(source_admission)
            else:
                with quota_accounting_admission(
                    runtime_root=runtime_root,
                    registry_path=registry_path,
                    goal_id=safe_goal_id,
                    goal_ref=goal_ref,
                    operation="quota_spend_commit",
                ) as source_admission:
                    with exclusive_cross_runtime_file_lock(
                        maintenance_target,
                        operation="quota_spend_runtime_artifact_commit",
                    ):
                        result = commit(source_admission)
    else:
        result = _quota_spend_commit_result(
            preview,
            source=source,
            generated_at=None,
            execute=False,
            runtime_root=runtime_root,
            expected_index_digest=expected_index_digest,
            goal_ref=None,
            source_admission=None,
        )
    payload = result.get("payload") if result is not None else None
    if not isinstance(payload, Mapping):
        raise RuntimeError("TypeScript quota spend commit omitted its payload")
    return dict(payload)


def verify_committed_quota_spend_from_preview(
    preview: Mapping[str, Any],
    status_payload: Mapping[str, Any],
    *,
    goal_id: str,
    source: str = DEFAULT_SLOT_SPEND_SOURCE,
    registry_path: Path | None = None,
    goal_ref: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Read-only verification of an exact committed quota spend receipt after ambiguous transport."""

    from ...runtime import validate_goal_id_path_segment

    safe_goal_id = validate_goal_id_path_segment(str(goal_id or ""))
    raw_runtime_root = status_payload.get("runtime_root")
    if not raw_runtime_root:
        return None
    runtime_root = Path(str(raw_runtime_root)).expanduser()
    with quota_accounting_admission(
        runtime_root=runtime_root,
        registry_path=registry_path,
        goal_id=safe_goal_id,
        goal_ref=goal_ref,
        operation="quota_spend_verify_committed",
        lock_legacy_index=False,
    ) as source_admission:
        result = _quota_spend_commit_result(
            preview, source=source, generated_at=None, execute=True,
            runtime_root=runtime_root, expected_index_digest=None,
            goal_ref=goal_ref, source_admission=source_admission,
            registry_path=registry_path, verify_only=True,
        )
    if result is None or result.get("status") != "replayed":
        return None
    payload = result.get("payload")
    return dict(payload) if isinstance(payload, Mapping) else None

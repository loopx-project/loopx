"""Qualify the two original role sessions against a committed C1 predecessor."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from pathlib import Path
from typing import Any

from ...codex_app_thread_activity import indexed_active_codex_rollout
from ...hosts.codex_rollout_file import read_completed_exec_turn_message
from ...registry import find_registry_goal
from ..content_digest import BARE_SHA256_PATTERN
from ..effect_runtime import effect_runtime_result
from ..goals.first_party_host_admission import FirstPartyHostGoalAdmission
from ..projects.registry_codec import project_registry_transaction
from .driver import session_identity_fields, turn_host_lineage
from .journal_store import load_turn_journal, turn_journal_path
from .turn_journal_runtime import interpret_turn_journal_projection


def role_creation_binding(runtime_root: Path, admission: FirstPartyHostGoalAdmission) -> str | None:
    """Bind runtime-compatible Goals to their original canonical creation receipt."""
    source = admission.legacy_source_admission or admission
    if source.source_profile or source.legacy_registry_witness is None:
        return None
    with project_registry_transaction(source.registry_path, operation="codex_role_creation_read") as transaction:
        if transaction.source_read_witness() != source.legacy_registry_witness:
            raise ValueError("Goal registration changed before binding native roles")
        goal = find_registry_goal(transaction.payload_copy(), source.goal_id)
    operation = (goal or {}).get("creation_operation_id")
    if not isinstance(operation, str) or not operation:
        return None
    result = effect_runtime_result("coordination.local_authority.operation_receipt", {
        "schema_version": "loopx_local_coordination_operation_receipt_request_v0",
        "goal_id": source.goal_id, "runtime_root": str(runtime_root), "operation_id": operation,
    })
    if (not isinstance(result, Mapping) or result.get("status") != "found" or result.get("cursor") != "1"
            or result.get("goal_id") != source.goal_id or result.get("operation_id") != operation):
        return None
    receipts = result.get("receipts")
    if not isinstance(receipts, list) or len(receipts) != 1 or not isinstance(receipts[0], Mapping):
        return None
    receipt = receipts[0]
    digest = receipt.get("creation_identity_sha256")
    revision = result.get("provider_revision")
    if (receipt.get("schema_version") != "loopx_new_goal_authority_creation_receipt_v0"
            or receipt.get("goal_id") != source.goal_id or receipt.get("operation_id") != operation
            or not isinstance(digest, str) or BARE_SHA256_PATTERN.fullmatch(digest) is None
            or not isinstance(revision, str) or not revision):
        return None
    identity = [str(source.registry_path), source.goal_id, operation, digest, revision]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def _scope(source: Mapping[str, Any]) -> str:
    return str(source["session"]["context_policy"]["binding_scope"])


def resolve_role_predecessor(
    request: Mapping[str, Any], *, runtime_root: Path, turn_key: str,
    workspace: Path, home: Path, profile: str, creation_binding: str | None,
) -> dict[str, str]:
    """Read the predecessor under the existing Goal/Agent executor lane."""
    lineage = turn_host_lineage(request)
    goal_ref = request.get("goal_ref")
    if goal_ref is None and creation_binding is None:
        raise ValueError("Native role continuation requires the original canonical Goal creation")
    path = turn_journal_path(runtime_root, goal_id=lineage["goal_id"], turn_key=turn_key)
    journal = load_turn_journal(path)
    if journal is None or journal.get("status") != "committed":
        raise ValueError("Native role predecessor must be a committed Turn")
    checked = interpret_turn_journal_projection(journal, goal_id=lineage["goal_id"],
        agent_id=lineage["agent_id"], turn_key=turn_key)
    if checked.get("journal_consistent") is not True:
        raise ValueError("Native role predecessor journal is inconsistent")
    prior = journal["plan"]
    scope = _scope(request)
    prior_lineage = turn_host_lineage(prior)
    fields = session_identity_fields(scope)
    if (prior.get("goal_ref") != goal_ref or prior["host"].get("codex_role_native_profile") != profile
            or prior["host"].get("codex_role_creation_binding") != creation_binding
            or _scope(prior) != scope or any(prior_lineage[field] != lineage[field] for field in fields)):
        raise ValueError("Native role predecessor differs in Goal creation, profile or binding scope")
    observation = journal.get("codex_role_observation") or {}
    sessions = observation.get("sessions") or {}
    if set(sessions) != {"controller", "worker"}:
        raise ValueError("Native role predecessor has no complete session pair")
    for role, session in sessions.items():
        digest = observation.get(f"{role}_input_sha256")
        rollout = indexed_active_codex_rollout(home, session)
        try:
            matching = isinstance(digest, str) and rollout is not None and read_completed_exec_turn_message(
                rollout, session_id=session, workspace=str(workspace), input_sha256=digest,
            ) is not None
        except (OSError, ValueError):
            matching = False
        if not matching:
            raise ValueError(f"The original {role} session has no matching latest completion")
    return dict(sessions)

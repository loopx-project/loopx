"""Qualify the two original role sessions against a committed C1 predecessor."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import importlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..content_digest import BARE_SHA256_PATTERN

if TYPE_CHECKING:
    from ..goals.first_party_host_admission import FirstPartyHostGoalAdmission

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "indexed_active_codex_rollout": ("...codex_app_thread_activity", "indexed_active_codex_rollout"),
    "read_completed_exec_turn_message": (
        "...hosts.codex_rollout_file",
        "read_completed_exec_turn_message",
    ),
    "find_registry_goal": ("...registry", "find_registry_goal"),
    "effect_runtime_result": ("..effect_runtime", "effect_runtime_result"),
    "FirstPartyHostGoalAdmission": ("..goals.first_party_host_admission", "FirstPartyHostGoalAdmission"),
    "capture_first_party_host_goal_ref": (
        "..goals.first_party_host_admission",
        "capture_first_party_host_goal_ref",
    ),
    "project_registry_transaction": ("..projects.registry_codec", "project_registry_transaction"),
    "SessionBindingScope": (".driver", "SessionBindingScope"),
    "session_identity_fields": (".driver", "session_identity_fields"),
    "turn_host_lineage": (".driver", "turn_host_lineage"),
    "load_turn_journal": (".journal_store", "load_turn_journal"),
    "turn_journal_path": (".journal_store", "turn_journal_path"),
    "interpret_turn_journal_projection": (".turn_journal_runtime", "interpret_turn_journal_projection"),
}


def _resolve(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


def role_creation_binding(runtime_root: Path, admission: FirstPartyHostGoalAdmission) -> str | None:
    """Bind runtime-compatible Goals to their original canonical creation receipt."""
    source = admission.legacy_source_admission or admission
    if source.source_profile or source.legacy_registry_witness is None:
        return None
    return _current_role_creation_binding(
        runtime_root, source.registry_path, source.goal_id, witness=source.legacy_registry_witness,
    )


def _current_role_creation_binding(
    runtime_root: Path, registry_path: Path, goal_id: str, *, witness: Mapping[str, str] | None = None,
) -> str | None:
    registry_tx = _resolve("project_registry_transaction")
    with registry_tx(registry_path, operation="codex_role_creation_read") as transaction:
        observed_witness = transaction.source_read_witness()
        if witness is not None and observed_witness != witness:
            raise ValueError("Goal registration changed before binding native roles")
        goal = _resolve("find_registry_goal")(transaction.payload_copy(), goal_id)
    operation = (goal or {}).get("creation_operation_id")
    binding = role_creation_receipt_binding(runtime_root, registry_path, goal_id, operation)
    if binding is None:
        return None
    if witness is None:
        with registry_tx(registry_path, operation="codex_role_creation_readback") as transaction:
            if transaction.source_read_witness() != observed_witness:
                raise ValueError("Goal registration changed while reading the original Turn")
    return binding


def role_creation_receipt_binding(
    runtime_root: Path, registry_path: Path, goal_id: str, operation: object,
) -> str | None:
    """Read the registered creation receipt without acquiring launch authority."""
    if not isinstance(operation, str) or not operation:
        return None
    result = _resolve("effect_runtime_result")("coordination.local_authority.operation_receipt", {
        "schema_version": "loopx_local_coordination_operation_receipt_request_v0",
        "goal_id": goal_id, "runtime_root": str(runtime_root), "operation_id": operation,
    })
    if (not isinstance(result, Mapping) or result.get("status") != "found" or result.get("cursor") != "1"
            or result.get("goal_id") != goal_id or result.get("operation_id") != operation):
        return None
    receipts = result.get("receipts")
    if not isinstance(receipts, list) or len(receipts) != 1 or not isinstance(receipts[0], Mapping):
        return None
    receipt = receipts[0]
    digest = receipt.get("creation_identity_sha256")
    revision = result.get("provider_revision")
    if (receipt.get("schema_version") != "loopx_new_goal_authority_creation_receipt_v0"
            or receipt.get("goal_id") != goal_id or receipt.get("operation_id") != operation
            or not isinstance(digest, str) or BARE_SHA256_PATTERN.fullmatch(digest) is None
            or not isinstance(revision, str) or not revision):
        return None
    identity = [str(registry_path), goal_id, operation, digest, revision]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def require_original_controller_attachment(
    journal: Mapping[str, Any], *, runtime_root: Path, registry_path: Path, goal_id: str, session_id: str,
) -> None:
    """Verify a native session against the same journal snapshot being projected."""
    observation = journal.get("codex_role_observation") or {}
    if observation.get("sessions", {}).get("controller") != session_id:
        raise ValueError("Turn does not belong to the original native Controller session")
    plan = journal["plan"]
    registry_path = registry_path.expanduser().resolve()
    current_goal_ref = _resolve("capture_first_party_host_goal_ref")(registry_path=registry_path, goal_id=goal_id)
    if plan.get("goal_ref") is not None or current_goal_ref is not None:
        if plan.get("goal_ref") == current_goal_ref:
            return
    else:
        recorded = plan["host"].get("codex_role_creation_binding")
        if recorded and recorded == _current_role_creation_binding(runtime_root, registry_path, goal_id):
            return
    raise ValueError("The original native role Goal creation no longer matches")


def _scope(source: Mapping[str, Any]) -> str:
    policy = source["session"]["context_policy"]
    binding_scope = _resolve("SessionBindingScope")
    return binding_scope(policy.get("binding_scope", binding_scope.TODO)).value


def native_role_input_sha256(observation: Mapping[str, Any], role: str) -> str | None:
    calls = observation.get("native_calls")
    call = calls.get(role) if isinstance(calls, Mapping) else None
    digest = call.get("input_sha256") if isinstance(call, Mapping) else observation.get(f"{role}_input_sha256")
    return digest if isinstance(digest, str) else None


def resolve_role_predecessor(
    request: Mapping[str, Any], *, runtime_root: Path, turn_key: str,
    workspace: Path, home: Path, profile: str, creation_binding: str | None,
) -> dict[str, str]:
    """Read the predecessor under the existing Goal/Agent executor lane."""
    host_lineage = _resolve("turn_host_lineage")
    lineage = host_lineage(request)
    goal_ref = request.get("goal_ref")
    if goal_ref is None and creation_binding is None:
        raise ValueError("Native role continuation requires the original canonical Goal creation")
    path = _resolve("turn_journal_path")(runtime_root, goal_id=lineage["goal_id"], turn_key=turn_key)
    journal = _resolve("load_turn_journal")(path)
    if journal is None or journal.get("status") != "committed":
        raise ValueError("Native role predecessor must be a committed Turn")
    checked = _resolve("interpret_turn_journal_projection")(journal, goal_id=lineage["goal_id"],
        agent_id=lineage["agent_id"], turn_key=turn_key)
    if checked.get("journal_consistent") is not True:
        raise ValueError("Native role predecessor journal is inconsistent")
    prior = journal["plan"]
    scope = _scope(request)
    prior_lineage = host_lineage(prior)
    fields = _resolve("session_identity_fields")(scope)
    if (prior.get("goal_ref") != goal_ref or prior["host"].get("codex_role_native_profile") != profile
            or prior["host"].get("codex_role_creation_binding") != creation_binding
            or _scope(prior) != scope or any(prior_lineage[field] != lineage[field] for field in fields)):
        raise ValueError("Native role predecessor differs in Goal creation, profile or binding scope")
    observation = journal.get("codex_role_observation") or {}
    sessions = observation.get("sessions") or {}
    if set(sessions) != {"controller", "worker"}:
        raise ValueError("Native role predecessor has no complete session pair")
    find_rollout = _resolve("indexed_active_codex_rollout")
    read_turn_msg = _resolve("read_completed_exec_turn_message")
    for role, session in sessions.items():
        digest = native_role_input_sha256(observation, role)
        rollout = find_rollout(home, session)
        try:
            matching = isinstance(digest, str) and rollout is not None and read_turn_msg(
                rollout, session_id=session, workspace=str(workspace), input_sha256=digest,
            ) is not None
        except (OSError, ValueError):
            matching = False
        if not matching:
            raise ValueError(f"The original {role} session has no matching latest completion")
    return dict(sessions)

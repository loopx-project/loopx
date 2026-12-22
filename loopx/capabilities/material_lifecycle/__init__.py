"""Material Lifecycle contracts for explicit Goal or project source owners."""

from importlib import import_module as _import_module
from typing import Any as _Any

# Catalog discovery imports this package before catalog_entry. Resolve the
# public contracts only when a caller selects them, in the original export order.
_EXPORTS = {
    "MATERIAL_CANDIDATE_REVISION_APPLY_RECEIPT_SCHEMA_VERSION": "revision",
    "MATERIAL_CANDIDATE_REVISION_PROPOSAL_SCHEMA_VERSION": "revision",
    "MATERIAL_CANDIDATE_REVISION_ROLLBACK_RECEIPT_SCHEMA_VERSION": "revision",
    "MaterialCandidateRevisionProvider": "revision",
    "MaterialCandidateRevisionReconciliation": "revision",
    "apply_material_candidate_revision": "revision",
    "build_material_candidate_revision_proposal": "revision",
    "rollback_material_candidate_revision": "revision",
    "MaterialProjectScope": "ownership",
    "MaterialProjectScopeVerifier": "ownership",
    "MATERIAL_CANDIDATE_INTAKE_APPLY_RECEIPT_SCHEMA_VERSION": "intake",
    "MATERIAL_CANDIDATE_INTAKE_PROPOSAL_SCHEMA_VERSION": "intake",
    "MATERIAL_CANDIDATE_INTAKE_ROLLBACK_RECEIPT_SCHEMA_VERSION": "intake",
    "MATERIAL_EXPLORE_EXECUTION_RECEIPT_SCHEMA_VERSION": "explore_execution",
    "MATERIAL_EXPLORE_INTENT_SCHEMA_VERSION": "decision_planning",
    "MATERIAL_INTAKE_RANKING_SETTLEMENT_SCHEMA_VERSION": "settlement",
    "MATERIAL_LIFECYCLE_ARCHITECTURE_SCHEMA_VERSION": "architecture",
    "MATERIAL_LIFECYCLE_RANKING_APPLY_RECEIPT_SCHEMA_VERSION": "ranked_state",
    "MATERIAL_LIFECYCLE_RECEIPT_SCHEMA_VERSION": "lifecycle",
    "MATERIAL_LIFECYCLE_STATES": "inventory",
    "MATERIAL_MIGRATION_APPLY_RECEIPT_SCHEMA_VERSION": "apply",
    "MATERIAL_MIGRATION_PLAN_SCHEMA_VERSION": "inventory",
    "MATERIAL_MIGRATION_ROLLBACK_RECEIPT_SCHEMA_VERSION": "apply",
    "MATERIAL_RANKED_ENTRY_REBUILD_APPLY_RECEIPT_SCHEMA_VERSION": "rebuild",
    "MATERIAL_RANKED_ENTRY_REBUILD_PLAN_SCHEMA_VERSION": "rebuild",
    "MATERIAL_READABLE_PROJECTION_RECEIPT_SCHEMA_VERSION": "readable_projection",
    "MATERIAL_RANKED_STATE_REPAIR_APPLY_RECEIPT_SCHEMA_VERSION": "ranked_state",
    "MATERIAL_RANKED_STATE_REPAIR_PLAN_SCHEMA_VERSION": "ranked_state",
    "MATERIAL_RERANK_APPLY_RECEIPT_SCHEMA_VERSION": "ranking",
    "MATERIAL_RERANK_PROPOSAL_SCHEMA_VERSION": "ranking",
    "MATERIAL_WAVE_RERANK_PLAN_SCHEMA_VERSION": "ranking",
    "MATERIAL_SKILL_ID": "project_skill",
    "MATERIAL_SKILL_MANAGED_MARKER": "project_skill",
    "MATERIAL_SKILL_SCOPE": "project_skill",
    "MATERIAL_SKILL_SCOPE_FILE": "project_skill",
    "MATERIAL_STORE_INVENTORY_SCHEMA_VERSION": "inventory",
    "MaterialAuthoritySnapshot": "apply",
    "MaterialAuthorityTransition": "apply",
    "MaterialCandidateAppendReconciliation": "intake",
    "MaterialCandidateIntakeProvider": "intake",
    "MaterialCandidateReadback": "intake",
    "MaterialDecisionPlanning": "decision_planning",
    "MaterialDecisionPolicy": "decision_planning",
    "MaterialDecisionPolicyResult": "decision_planning",
    "MaterialDualReadReconciliation": "apply",
    "MaterialExploreCandidate": "explore_execution",
    "MaterialExploreExecution": "explore_execution",
    "MaterialInventoryProvider": "preparation",
    "MaterialMigrationApplyProvider": "apply",
    "MaterialMigrationPreparation": "preparation",
    "MaterialStagedCandidate": "intake",
    "MaterialStagedStore": "apply",
    "MaterialStoreSnapshot": "preparation",
    "apply_material_candidate_intake": "intake",
    "apply_material_migration": "apply",
    "build_material_candidate_intake_proposal": "intake",
    "build_material_explore_intent": "decision_planning",
    "build_material_intake_ranking_settlement": "settlement",
    "build_material_lifecycle_architecture_packet": "architecture",
    "build_material_lifecycle_ranking_apply_receipt": "ranked_state",
    "build_material_lifecycle_receipt": "lifecycle",
    "build_material_migration_plan": "inventory",
    "build_material_ranked_entry_rebuild_apply_receipt": "rebuild",
    "build_material_ranked_entry_rebuild_plan": "rebuild",
    "build_material_ranked_state_repair_apply_receipt": "ranked_state",
    "build_material_ranked_state_repair_plan": "ranked_state",
    "build_material_readable_projection": "readable_projection",
    "build_material_rerank_apply_receipt": "ranking",
    "build_material_rerank_proposal": "ranking",
    "build_material_store_inventory": "inventory",
    "canonical_material_skill_source": "project_skill",
    "derive_material_ranked_entry_ref": "rebuild",
    "execute_material_explore_intent": "explore_execution",
    "inspect_project_material_skill": "project_skill",
    "inspect_material_ranked_state": "ranked_state",
    "install_project_material_skill": "project_skill",
    "material_skill_digest": "project_skill",
    "material_rerank_receipt_chunks": "ranking",
    "plan_material_single_move": "ranking",
    "plan_material_wave_rerank": "ranking",
    "plan_material_decision_actions": "decision_planning",
    "prepare_material_migration": "preparation",
    "project_material_skill_target": "project_skill",
    "rollback_material_candidate_intake": "intake",
    "rollback_material_migration": "apply",
    "resolve_material_ranking_lineage_receipt": "ranked_state",
    "uninstall_project_material_skill": "project_skill",
}
__all__ = list(_EXPORTS)


def __getattr__(name: str) -> _Any:
    owner = _EXPORTS.get(name)
    if owner is not None:
        value = getattr(_import_module(f".{owner}", __name__), name)
    elif name in _EXPORTS.values():
        # The original eager imports also exposed the owner modules directly.
        value = _import_module(f".{name}", __name__)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__) | set(_EXPORTS.values()))

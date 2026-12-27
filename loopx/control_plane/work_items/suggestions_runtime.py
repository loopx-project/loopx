"""Thin Python transport for the canonical TypeScript Goal SuggestionProposal owner."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from ...agent_registry import registered_agent_ids_from_registry
from ...history import load_registry
from ...paths import resolve_runtime_root
from ...runtime import validate_goal_id_path_segment
from ..coordination.authority_source_capture import authority_registry_source
from ..coordination.local_authority import local_authority_is_promoted
from ..effect_runtime import (
    CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
    effect_runtime_request_scope,
    effect_runtime_result,
)
from ..runtime.public_safety import public_safe_compact_text
from ..runtime.run_index_source import read_run_index_snapshot
from ..runtime.status_classifications import DREAMING_ADVISORY_CLASSIFICATIONS
from ..runtime.time import now_utc_iso
from ..todos.provider_projection import settle_canonical_todo_projection

_TARGET_LAYER_BY_DREAMING_TYPE = {
    "refactor_warning": "root_cause_fix", "memory_consolidation": "lesson_or_rule",
    "archive_suggestion": "automated_check", "exploration": "product_capability",
}


def _dreaming_candidate_from_summary(*, proposal_id: str, proposal_type: str, summary_text: str) -> dict[str, Any]:
    clean_summary = public_safe_compact_text(summary_text, limit=480) or f"Dreaming proposal {proposal_id}"
    return {
        "proposal_id": proposal_id, "fingerprint": f"dreaming.{proposal_id}",
        "source_kind": "trajectory_friction", "evidence_level": "observed",
        "title": clean_summary[:200], "problem_summary": clean_summary, "root_cause": clean_summary,
        "proposed_solution": f"Review and promote Dreaming {proposal_type} proposal {proposal_id} into a bounded delivery Todo.",
        "target_layer": _TARGET_LAYER_BY_DREAMING_TYPE.get(proposal_type, "product_capability"),
        "draft": {
            "kind": "workflow_change", "affected_artifacts": ["ACTIVE_GOAL_STATE.md"],
            "verification_plan": "Verify promoted canonical Todo outcome against Goal acceptance.",
            "falsification_criterion": "Close or revert if repeated run-history signal does not decrease.",
        },
    }


def collect_imported_dreaming_history(*, runtime_root: Path, goal_id: str) -> dict[str, Any]:
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    snapshot = read_run_index_snapshot(
        index_path, tolerate_undecodable=True, skip_invalid_encoding=True, observe_source_revision=False,
    )
    proposals: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    for row in snapshot.records:
        if not isinstance(row, dict):
            continue
        row_goal, classification = str(row.get("goal_id") or goal_id), str(row.get("classification") or "")
        raw_dreaming = row.get("dreaming")
        if classification in DREAMING_ADVISORY_CLASSIFICATIONS and isinstance(raw_dreaming, dict):
            pid = str(raw_dreaming.get("proposal_id") or "").strip()
            if pid:
                embedded = row.get("suggestion_proposal")
                if isinstance(embedded, dict) and str(embedded.get("proposal_id") or "") == pid:
                    candidate = dict(embedded)
                else:
                    ptype = str(raw_dreaming.get("proposal_type") or "exploration")
                    summary_text = str(row.get("summary") or row.get("recommended_action") or f"Dreaming proposal {pid}")
                    candidate = _dreaming_candidate_from_summary(proposal_id=pid, proposal_type=ptype, summary_text=summary_text)
                candidate["goal_id"] = row_goal
                if isinstance(row.get("generated_at"), str):
                    candidate["created_at"] = row["generated_at"]
                proposals.append(candidate)
        raw_dec = row.get("dreaming_decision")
        if isinstance(raw_dec, dict) and str(raw_dec.get("proposal_id") or "").strip():
            pid = str(raw_dec["proposal_id"]).strip()
            raw_src = row.get("source_dreaming_proposal")
            src = raw_src if isinstance(raw_src, dict) else {}
            ptype, summary_text = str(src.get("proposal_type") or "exploration"), str(src.get("summary") or f"Dreaming proposal {pid}")
            decisions.append({
                "goal_id": row_goal, "proposal_id": pid, "decision": raw_dec.get("decision"),
                "promoted_todo_id": raw_dec.get("promoted_todo_id"), "reason_summary": raw_dec.get("reason_summary"),
                "generated_at": row.get("generated_at"),
                "fallback_proposal": _dreaming_candidate_from_summary(proposal_id=pid, proposal_type=ptype, summary_text=summary_text),
            })
    return {"corrupt_history_rows": int(snapshot.invalid_count + snapshot.undecodable_count), "proposals": proposals, "decisions": decisions}


@effect_runtime_request_scope()
def execute_goal_suggestions(
    *, registry_path: Path, goal_id: str, operation: str, parameters: Mapping[str, Any] | None = None,
    runtime_root_override: str | Path | None = None, actor_agent_id: str | None = None,
    dry_run: bool = False, record_dreaming_history: bool = True, sync_global: bool = False,
) -> dict[str, Any]:
    safe_goal_id = validate_goal_id_path_segment(goal_id)
    params = dict(parameters or {})
    reserved = {
        "runtime_root", "goal_id", "operation", "registered_agents",
        "registry_source", "observed_at", "dry_run", "imported_dreaming",
    }
    if set(params) & reserved:
        raise ValueError("suggestion parameters cannot override source-owned routing facts")

    registry = load_registry(registry_path) if registry_path.exists() else {}
    runtime_root = resolve_runtime_root(
        registry,
        str(runtime_root_override) if runtime_root_override is not None else None,
        registry_path=registry_path,
    )
    if not local_authority_is_promoted(runtime_root=runtime_root, goal_id=safe_goal_id):
        if operation == "inspect":
            return {
                "schema_version": "goal_suggestion_result_v0", "ok": True, "status": "unpromoted_empty",
                "changed": False, "goal_id": safe_goal_id, "provider_revision": None, "queue_revision": 0,
                "active_proposals": [], "proposals": [], "suppressions": [],
                "reflect_metrics": {
                    "eligible_count": 0, "decided_count": 0, "adopted_count": 0, "dismissed_count": 0,
                    "deferred_count": 0, "open_count": 0, "adoption_rate": None, "decision_coverage": None,
                },
                "execution_authority_granted": False,
            }
        raise ValueError(f"canonical Goal authority is required for suggestion {operation} on {safe_goal_id}")

    if operation in {"propose", "decide"} and not params.get("operation_id"):
        params["operation_id"] = f"suggestion-{operation}:{uuid4().hex}"

    with authority_registry_source(registry_path) as registry_source:
        registered = registered_agent_ids_from_registry(registry_path, safe_goal_id)

    imported_dreaming = (
        collect_imported_dreaming_history(runtime_root=runtime_root, goal_id=safe_goal_id)
        if operation in {"inspect", "propose", "decide"} else None
    )
    payload: dict[str, Any] = {
        **params, "runtime_root": str(runtime_root.resolve()), "goal_id": safe_goal_id,
        "operation": operation, "actor_agent_id": actor_agent_id, "registered_agents": registered,
        "registry_source": registry_source, "observed_at": now_utc_iso(), "dry_run": bool(dry_run),
        **({"imported_dreaming": imported_dreaming} if imported_dreaming is not None else {}),
    }
    result = effect_runtime_result("goal.suggestions.execute", payload, timeout=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS)
    if not isinstance(result, dict):
        raise TypeError("Goal suggestions owner returned an invalid payload")

    if operation == "decide" and not dry_run and result.get("ok") is True and result.get("adopted_todo_id") and isinstance(result.get("todo"), dict):
        todo_obj = result["todo"]
        settle_canonical_todo_projection(
            {
                "ok": True, "operation_id": params["operation_id"], "goal_id": safe_goal_id, "role": "agent",
                "todo_id": str(result["adopted_todo_id"]), "todo": str(todo_obj.get("text") or ""),
                "dry_run": False, "added": bool(result.get("todo_added")),
                "already_exists": not bool(result.get("todo_added")), "status": result.get("status"),
                "changed": bool(result.get("changed")), "provider_revision": result.get("provider_revision"),
                "cursor": result.get("cursor"), "source_authority": result.get("source_authority"),
                "decision_read_from_provider": result.get("decision_read_from_provider"),
                "legacy_fallback_used": result.get("legacy_fallback_used"),
                "projection_delivery": result.get("projection_delivery"),
            },
            registry_path=registry_path, runtime_root=runtime_root, goal_id=safe_goal_id,
        )
    if (
        operation == "decide" and record_dreaming_history and not dry_run
        and result.get("ok") is True and result.get("changed") is True
        and str(result.get("decision") or "") in {"adopt", "defer", "dismiss"}
    ):
        from ...dreaming import append_dreaming_decision_history

        mapped = {"adopt": "approve", "defer": "defer", "dismiss": "reject"}[str(result["decision"])]
        reason_text = str(params.get("reason") or f"Card {result['decision']} decision recorded via canonical Goal suggestion queue.")
        dream_record = append_dreaming_decision_history(
            registry_path=registry_path,
            runtime_root_override=str(runtime_root_override) if runtime_root_override is not None else None,
            goal_id=safe_goal_id, proposal_id=str(result["proposal_id"]), decision=mapped,
            reason_summary=reason_text,
            promoted_todo_id=str(result["promoted_todo_id"]) if result.get("promoted_todo_id") else None,
            todo_added=bool(result.get("todo_added")),
            claimed_by=str(params["claimed_by"]) if params.get("claimed_by") else None,
            fallback_summary=str(result.get("proposal_summary") or ""),
            dry_run=False, sync_global=sync_global,
        )
        result["dreaming_history_recorded"] = bool(dream_record.get("appended"))
        result["dreaming_classification"] = dream_record.get("classification")
    return result

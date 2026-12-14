"""Shared control-plane owner for proof-gated replan successor publication and recovery."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from ...runtime import validate_goal_id_path_segment
from ..coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
    canonical_todo_summary_fields,
    local_authority_is_promoted,
    read_canonical_todos_if_promoted,
)
from ..goals.acceptance import (
    GoalAcceptanceRejected,
    inspect_goal_acceptance,
    public_goal_acceptance,
    refine_goal_outcome,
)
from ..goals.activation import goal_is_stopped
from ..goals.state_resolution import resolve_goal_state
from ..hook_runtime.request_scope import current_hook_registry_snapshots, load_scoped_registry
from ..projects.registry_codec import load_registry
from ..quota.settlement import SettlementIdentity, read_heartbeat_settlement
from ..runtime.private_permissions import protect_private_path
from ..runtime.runtime_projection_route import resolve_goal_source_runtime_route
from ..todos.contract import normalize_todo_id
from ..todos.list_readback import list_goal_todos
from ..todos.mutation_api import update_goal_todo
from ..todos.text import plan_todo_priority
from .journal_store import TURN_KEY_RE, load_turn_journal, turn_journal_path

STAGED_REPLAN_SUCCESSOR_RESUME_WHEN = "resume_at:9999-12-31T23:59:59Z"
REPLAN_SUCCESSOR_LOCATOR_SCHEMA_VERSION = "loopx_replan_successor_locator_v0"


def staged_successor_todo_id(settlement_identity: SettlementIdentity) -> str:
    """Return the deterministic Todo ID minted for a staged replan successor."""
    operation_id = f"turn-replan-successor:{settlement_identity.effect_id}"
    return "todo_" + hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:24]


def _load_committed_replan_settlement_journal(
    *,
    runtime_root: Path,
    registry_path: Path | None,
    settlement_identity: SettlementIdentity,
    turn_key: str,
    goal_ref: Mapping[str, object] | None,
    preloaded_journal: Mapping[str, Any] | None = None,
) -> Mapping[str, Any] | None:
    if not settlement_identity.replan_obligation_id or settlement_identity.todo_id or not turn_key:
        return None
    journal = (
        preloaded_journal
        if preloaded_journal is not None
        else load_turn_journal(
            turn_journal_path(runtime_root, goal_id=settlement_identity.goal_id, turn_key=turn_key)
        )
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
    if not (
        readback is not None
        and readback.settlement.failure is None
        and readback.settlement.value is not None
        and readback.writeback_run is not None
        and readback.writeback_event is not None
        and readback.spend_event is not None
    ):
        return None
    return journal


def has_committed_replan_settlement_proof(
    *,
    runtime_root: Path,
    registry_path: Path | None,
    settlement_identity: SettlementIdentity,
    turn_key: str,
    goal_ref: Mapping[str, object] | None,
) -> bool:
    """Verify both Turn journal commit status and durable settlement receipts."""
    return (
        _load_committed_replan_settlement_journal(
            runtime_root=runtime_root,
            registry_path=registry_path,
            settlement_identity=settlement_identity,
            turn_key=turn_key,
            goal_ref=goal_ref,
        )
        is not None
    )


def _source_runtime_root(
    *,
    registry_path: Path | None,
    runtime_root: Path,
    runtime_root_arg: str | None = None,
    goal_id: str | None,
) -> Path:
    if not goal_id or registry_path is None:
        return runtime_root.expanduser().resolve(strict=False)
    try:
        registry = (
            load_scoped_registry(registry_path, loader=load_registry)
            if current_hook_registry_snapshots() is not None
            else load_registry(registry_path)
        )
        route = resolve_goal_source_runtime_route(
            registry_path=registry_path,
            goal_id=goal_id,
            runtime_root_override=runtime_root_arg,
            registry=registry,
        )
        return Path(str(route["source_runtime_root"])).expanduser().resolve(strict=False)
    except (OSError, ValueError):
        return runtime_root.expanduser().resolve(strict=False)


def _active_goal_runtime(
    *,
    registry_path: Path | None,
    runtime_root: Path,
    runtime_root_arg: str | None = None,
    goal_id: str | None,
) -> tuple[bool, Path]:
    if not goal_id or registry_path is None:
        return False, runtime_root
    try:
        registry = (
            load_scoped_registry(registry_path, loader=load_registry)
            if current_hook_registry_snapshots() is not None
            else load_registry(registry_path)
        )
        route = resolve_goal_source_runtime_route(
            registry_path=registry_path,
            goal_id=goal_id,
            runtime_root_override=runtime_root_arg,
            registry=registry,
        )
        source_registry_path = Path(str(route["source_registry"]))
        source_registry = (
            load_scoped_registry(source_registry_path, loader=load_registry)
            if current_hook_registry_snapshots() is not None
            else load_registry(source_registry_path)
        )
        goal, _, _ = resolve_goal_state(
            registry=source_registry,
            goal_id=goal_id,
            project_override=None,
            state_file_override=None,
        )
    except (OSError, ValueError):
        return False, runtime_root
    if goal is None or goal_is_stopped(goal):
        return False, runtime_root
    effective_runtime = Path(str(route["source_runtime_root"])).expanduser().resolve(strict=False)
    return True, effective_runtime


def _replan_successor_locator_path(runtime_root: Path, *, goal_id: str, todo_id: str) -> Path:
    safe_goal_id = validate_goal_id_path_segment(goal_id)
    safe_todo_id = normalize_todo_id(todo_id)
    if not safe_todo_id:
        raise ValueError("replan successor locator requires a valid todo_id")
    return runtime_root / "goals" / safe_goal_id / "replan-successors" / f"{safe_todo_id}.json"


def save_replan_successor_turn_locator(
    *,
    registry_path: Path | None,
    runtime_root: Path,
    runtime_root_arg: str | None = None,
    settlement_identity: SettlementIdentity,
    todo_id: str,
    turn_key: str,
    requested_outcome_id: str | None = None,
) -> Path:
    """Persist exact originating Turn key keyed by deterministic successor ID."""
    if (
        not settlement_identity.goal_id
        or not settlement_identity.agent_id
        or not settlement_identity.replan_obligation_id
        or settlement_identity.todo_id
        or not TURN_KEY_RE.fullmatch(turn_key)
    ):
        raise ValueError("replan successor locator requires a Todo-less replan Turn identity")
    effective_runtime = _source_runtime_root(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=runtime_root_arg,
        goal_id=settlement_identity.goal_id,
    )
    path = _replan_successor_locator_path(
        effective_runtime, goal_id=settlement_identity.goal_id, todo_id=todo_id,
    )
    if path.is_symlink():
        raise ValueError("replan successor locator path must not be a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    protect_private_path(path.parent, directory=True)
    payload: dict[str, Any] = {
        "schema_version": REPLAN_SUCCESSOR_LOCATOR_SCHEMA_VERSION,
        "goal_id": settlement_identity.goal_id,
        "agent_id": settlement_identity.agent_id,
        "todo_id": todo_id,
        "turn_key": turn_key,
        "replan_obligation_id": settlement_identity.replan_obligation_id,
        "turn_instance_id": settlement_identity.turn_instance_id,
    }
    if isinstance(requested_outcome_id, str) and requested_outcome_id.strip():
        payload["requested_outcome_id"] = requested_outcome_id.strip()
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        protect_private_path(temporary)
        handle = os.fdopen(descriptor, "w", encoding="utf-8")
        descriptor = -1
        with handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temporary, path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
    return path


def remove_replan_successor_turn_locator(
    *,
    registry_path: Path | None,
    runtime_root: Path,
    runtime_root_arg: str | None = None,
    goal_id: str,
    todo_id: str,
) -> None:
    """Remove a consumed or superseded successor locator file."""
    effective_runtime = _source_runtime_root(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=runtime_root_arg,
        goal_id=goal_id,
    )
    try:
        path = _replan_successor_locator_path(effective_runtime, goal_id=goal_id, todo_id=todo_id)
    except ValueError:
        return
    path.unlink(missing_ok=True)


def _load_replan_successor_locator_doc(
    runtime_root: Path,
    *,
    goal_id: str,
    todo_id: str,
) -> dict[str, Any] | None:
    try:
        path = _replan_successor_locator_path(runtime_root, goal_id=goal_id, todo_id=todo_id)
    except ValueError:
        return None
    if not path.exists() or path.is_symlink() or not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(doc, Mapping):
        return None
    turn_key = doc.get("turn_key")
    agent_id = doc.get("agent_id")
    obligation_id = doc.get("replan_obligation_id")
    if (
        doc.get("schema_version") != REPLAN_SUCCESSOR_LOCATOR_SCHEMA_VERSION
        or doc.get("goal_id") != goal_id
        or doc.get("todo_id") != todo_id
        or not isinstance(agent_id, str)
        or not agent_id
        or not isinstance(obligation_id, str)
        or not obligation_id
        or not isinstance(turn_key, str)
        or not TURN_KEY_RE.fullmatch(turn_key)
    ):
        return None
    return dict(doc)


def _load_replan_successor_locator_details(
    runtime_root: Path,
    *,
    goal_id: str,
    todo_id: str,
    agent_id: str,
    replan_obligation_id: str,
) -> tuple[str, str | None] | None:
    doc = _load_replan_successor_locator_doc(runtime_root, goal_id=goal_id, todo_id=todo_id)
    if (
        doc is None
        or doc.get("agent_id") != agent_id
        or doc.get("replan_obligation_id") != replan_obligation_id
    ):
        return None
    raw_outcome_id = doc.get("requested_outcome_id")
    requested_outcome_id = (
        raw_outcome_id.strip()
        if isinstance(raw_outcome_id, str) and raw_outcome_id.strip()
        else None
    )
    return str(doc["turn_key"]), requested_outcome_id


def _load_replan_successor_turn_locator(
    runtime_root: Path,
    *,
    goal_id: str,
    todo_id: str,
    agent_id: str,
    replan_obligation_id: str,
) -> str | None:
    details = _load_replan_successor_locator_details(
        runtime_root,
        goal_id=goal_id,
        todo_id=todo_id,
        agent_id=agent_id,
        replan_obligation_id=replan_obligation_id,
    )
    return details[0] if details is not None else None


def outcome_contract_snapshot(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    acceptance = public_goal_acceptance(
        inspect_goal_acceptance(
            registry_path=registry_path,
            goal_id=goal_id,
            runtime_root=str(runtime_root),
            agent_id=agent_id,
            include_work_details=False,
        )
    )
    contract = acceptance.get("goal_acceptance_contract")
    reqs = contract.get("outcome_requirements") if isinstance(contract, Mapping) else {}
    reqs_map = reqs if isinstance(reqs, Mapping) else {}
    return (
        str(acceptance.get("provider_revision") or ""),
        [dict(o) for o in (reqs_map.get("outcomes") or []) if isinstance(o, Mapping)],
        [dict(g) for g in (reqs_map.get("acceptance_gaps") or []) if isinstance(g, Mapping)],
    )


def _select_outcome_ids_for_successor(
    *,
    outcomes: list[dict[str, Any]],
    gaps: list[dict[str, Any]],
    agent_id: str,
    requested_outcome_id: str | None,
) -> list[str]:
    if requested_outcome_id:
        return [requested_outcome_id]
    uncovered_ids = [
        str(g["outcome_id"])
        for g in gaps
        if g.get("kind") == "goal_outcome_uncovered"
        and g.get("agent_id") == agent_id
        and g.get("outcome_id")
    ]
    if uncovered_ids:
        return list(dict.fromkeys(uncovered_ids))
    owned_ids = [
        str(o["id"])
        for o in outcomes
        if o.get("owner_agent_id") == agent_id and o.get("id")
    ]
    return owned_ids if len(owned_ids) == 1 else []


def link_settled_replan_successor_to_outcomes(
    *,
    registry_path: Path,
    runtime_root: Path,
    settlement_identity: SettlementIdentity,
    todo_id: str,
    requested_outcome_id: str | None,
) -> tuple[bool, bool, str | None, str | None]:
    """Idempotently bind a settled replan successor Todo to its owning Goal outcome(s).

    Returns ``(outcomes_linked, outcome_changed, error_code, error_detail)``.
    """
    effective_runtime = _source_runtime_root(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=str(runtime_root),
        goal_id=settlement_identity.goal_id,
    )
    if not requested_outcome_id and not local_authority_is_promoted(
        runtime_root=effective_runtime, goal_id=settlement_identity.goal_id
    ):
        return True, False, None, None
    rev, outcomes, gaps = outcome_contract_snapshot(
        registry_path=registry_path,
        runtime_root=effective_runtime,
        goal_id=settlement_identity.goal_id,
        agent_id=settlement_identity.agent_id,
    )
    if not outcomes and not requested_outcome_id:
        return True, False, None, None
    by_id = {str(o["id"]): o for o in outcomes if o.get("id")}
    if requested_outcome_id:
        explicit = by_id.get(requested_outcome_id)
        if explicit is None or explicit.get("owner_agent_id") != settlement_identity.agent_id:
            return (
                False,
                False,
                "replan_successor_outcome_unavailable",
                f"replan_successor outcome_id {requested_outcome_id!r} was not available for binding.",
            )
    target_ids = _select_outcome_ids_for_successor(
        outcomes=outcomes,
        gaps=gaps,
        agent_id=settlement_identity.agent_id,
        requested_outcome_id=requested_outcome_id,
    )
    changed = False
    first_code: str | None = None
    errors: list[str] = []
    for oid in dict.fromkeys(target_ids):
        existing = by_id.get(oid)
        if existing is None or (
            requested_outcome_id and existing.get("owner_agent_id") != settlement_identity.agent_id
        ):
            continue
        if todo_id in [str(tid) for tid in (existing.get("todo_ids") or [])]:
            continue
        try:
            refined = refine_goal_outcome(
                registry_path=registry_path,
                goal_id=settlement_identity.goal_id,
                refinement={"outcome_id": oid, "todo_ids": [todo_id]},
                expected_provider_revision=rev,
                operation_id=f"turn-replan-outcome-bind:{settlement_identity.effect_id}:{oid}",
                agent_id=settlement_identity.agent_id,
                runtime_root=str(effective_runtime),
                execute=True,
            )
            rev = str(refined.get("provider_revision") or rev)
            changed = True
        except GoalAcceptanceRejected as exc:
            if first_code is None:
                first_code = exc.code
            detail = exc.payload.get("error_detail") if isinstance(exc.payload, Mapping) else None
            errors.append(str(detail) if isinstance(detail, str) and detail else exc.code)
    if errors:
        return False, changed, first_code, "; ".join(errors)
    return True, changed, None, None


def _requested_outcome_id_from_journal_or_locator(
    runtime_root: Path,
    *,
    settlement_identity: SettlementIdentity,
    todo_id: str,
    turn_key: str,
    explicit_outcome_id: str | None = None,
    preloaded_journal: Mapping[str, Any] | None = None,
) -> str | None:
    if isinstance(explicit_outcome_id, str) and explicit_outcome_id.strip():
        return explicit_outcome_id.strip()
    if settlement_identity.replan_obligation_id:
        details = _load_replan_successor_locator_details(
            runtime_root,
            goal_id=settlement_identity.goal_id,
            todo_id=todo_id,
            agent_id=settlement_identity.agent_id,
            replan_obligation_id=settlement_identity.replan_obligation_id,
        )
        if details is not None and details[1]:
            return details[1]
    journal = preloaded_journal
    if journal is None:
        try:
            journal = load_turn_journal(
                turn_journal_path(runtime_root, goal_id=settlement_identity.goal_id, turn_key=turn_key)
            )
        except (OSError, ValueError):
            return None
    host_result = journal.get("host_result") if isinstance(journal, Mapping) else None
    spec = host_result.get("replan_successor") if isinstance(host_result, Mapping) else None
    raw_oid = spec.get("outcome_id") if isinstance(spec, Mapping) else None
    return raw_oid.strip() if isinstance(raw_oid, str) and raw_oid.strip() else None


def _read_candidate_todo_with_revision(
    *,
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
    goal_id: str,
    todo_id: str,
    status: str | None = "deferred",
    include_archived: bool = False,
) -> tuple[Mapping[str, Any] | None, str | None]:
    if not todo_id:
        return None, None
    listed = list_goal_todos(
        registry_path=registry_path,
        goal_id=goal_id,
        role="agent",
        status=status,
        todo_id=todo_id,
        runtime_root_arg=runtime_root_arg,
        include_archived=include_archived,
        read_scope="active",
        include_acceptance=False,
    )
    authority_read = listed.get("authority_read")
    provider_revision = (
        authority_read.get("provider_revision")
        if isinstance(authority_read, Mapping) and isinstance(authority_read.get("provider_revision"), str)
        else None
    )
    todo = listed.get("todo")
    if isinstance(todo, Mapping):
        matched = (
            todo
            if todo.get("todo_id") == todo_id
            and (include_archived or todo.get("archive_state") != "archive")
            else None
        )
        return matched, provider_revision
    todos = listed.get("todos") or []
    matched = next(
        (
            t
            for t in todos
            if isinstance(t, Mapping)
            and t.get("todo_id") == todo_id
            and (include_archived or t.get("archive_state") != "archive")
        ),
        None,
    )
    return matched, provider_revision


def _read_candidate_todo(
    *,
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
    goal_id: str,
    todo_id: str,
) -> Mapping[str, Any] | None:
    todo, _ = _read_candidate_todo_with_revision(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=runtime_root_arg,
        goal_id=goal_id,
        todo_id=todo_id,
    )
    return todo


def is_staged_deferred_candidate(todo: Mapping[str, Any] | None) -> bool:
    return (
        isinstance(todo, Mapping)
        and todo.get("role") == "agent"
        and todo.get("status") == "deferred"
        and todo.get("archive_state") != "archive"
        and todo.get("resume_when") == STAGED_REPLAN_SUCCESSOR_RESUME_WHEN
        and bool(todo.get("replan_obligation_id"))
        and bool(todo.get("claimed_by"))
    )


def matches_staged_successor(
    todo: Mapping[str, Any], spec: object, *, agent_id: str, replan_obligation_id: str | None,
) -> bool:
    """Check the pending body against the same proposal at settlement and publication."""
    if not (
        is_staged_deferred_candidate(todo)
        and todo.get("claimed_by") == agent_id
        and todo.get("replan_obligation_id") == replan_obligation_id
        and todo.get("task_class") == "advancement_task"
        and isinstance(spec, Mapping) and spec.get("mode") == "create_successor"
        and isinstance(spec.get("text"), str)
        and todo.get("action_kind") == spec.get("action_kind")
        and todo.get("target_key") == spec.get("target_key")
        # The create_successor contract supplies only an action and target.
        # Newly bound execution requirements must receive their own review.
        and all(todo.get(key) is None for key in ("task_repository", "task_domain", "continuation_policy"))
        and all(todo.get(key) in (None, []) for key in (
            "required_write_scopes", "required_capabilities", "target_capabilities", "explore_result_node_refs",
        ))
    ):
        return False
    try:
        # Use the Todo author's typed planner, including legacy priority prefixes.
        expected = plan_todo_priority({}, {"text": spec["text"], "priority": spec.get("priority") or "P1"})
    except ValueError:
        return False
    return todo.get("text") == expected["text"] and todo.get("priority") == expected["priority"]


def _is_published_replan_successor_candidate(
    todo: Mapping[str, Any] | None,
    *,
    replan_obligation_id: str | None = None,
    include_archived: bool = False,
) -> bool:
    if not isinstance(todo, Mapping) or todo.get("role") != "agent":
        return False
    is_archived = todo.get("archive_state") == "archive"
    if is_archived and not include_archived:
        return False
    return (
        todo.get("status") in {"open", "deferred", "blocked", "done"}
        and (not is_archived or todo.get("done") is True or todo.get("status") == "done")
        # Losing a claim cannot turn an unpublished placeholder into a published task.
        and todo.get("resume_when") != STAGED_REPLAN_SUCCESSOR_RESUME_WHEN
        and bool(todo.get("replan_obligation_id"))
        and (replan_obligation_id is None or todo.get("replan_obligation_id") == replan_obligation_id)
    )


def _finalize_published_replan_successor_outcome_binding(
    *,
    registry_path: Path,
    runtime_root: Path,
    effective_runtime: Path,
    runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity,
    target_id: str,
    turn_key: str,
    resolved_oid: str | None,
    todo_changed: bool,
    todo_opened: bool,
    base_result: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    outcomes_linked, outcome_changed, err_code, err_detail = link_settled_replan_successor_to_outcomes(
        registry_path=registry_path,
        runtime_root=effective_runtime,
        settlement_identity=settlement_identity,
        todo_id=target_id,
        requested_outcome_id=resolved_oid,
    )
    merged_base = dict(base_result) if isinstance(base_result, Mapping) else {}
    changed = bool(todo_changed or outcome_changed)
    if outcomes_linked:
        remove_replan_successor_turn_locator(
            registry_path=registry_path,
            runtime_root=runtime_root,
            runtime_root_arg=runtime_root_arg,
            goal_id=settlement_identity.goal_id,
            todo_id=target_id,
        )
        status = (
            str(merged_base["status"])
            if merged_base.get("status")
            else ("applied" if changed else "replayed")
        )
        return {
            **merged_base,
            "ok": True,
            "changed": changed,
            "status": status,
            "todo_id": target_id,
            "todo_opened": todo_opened,
            "outcomes_linked": True,
            "locator_retained": False,
        }
    save_replan_successor_turn_locator(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=runtime_root_arg,
        settlement_identity=settlement_identity,
        todo_id=target_id,
        turn_key=turn_key,
        requested_outcome_id=resolved_oid,
    )
    return {
        **merged_base,
        "ok": False,
        "changed": changed,
        "status": "outcome_binding_pending",
        "todo_id": target_id,
        "todo_opened": todo_opened,
        "outcomes_linked": False,
        "locator_retained": True,
        "error_code": err_code or "outcome_binding_rejected",
        "error": err_detail or err_code or "replan successor outcome binding failed",
    }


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
    requested_outcome_id: str | None = None,
    preloaded_journal: Mapping[str, Any] | None = None,
    dry_run: bool = False,
) -> dict[str, Any] | None:
    """Promote a staged deferred successor to open, or repair pending outcome binding on an already-published successor."""
    if selected_todo.get("todo_id"):
        return None
    committed_journal = _load_committed_replan_settlement_journal(
        runtime_root=runtime_root,
        registry_path=registry_path,
        settlement_identity=settlement_identity,
        turn_key=turn_key,
        goal_ref=goal_ref,
        preloaded_journal=preloaded_journal,
    )
    if committed_journal is None:
        return None
    expected_id = staged_successor_todo_id(settlement_identity)
    target_id = todo_id or expected_id
    if target_id != expected_id:
        return None
    current, expected_provider_revision = _read_candidate_todo_with_revision(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=runtime_root_arg,
        goal_id=settlement_identity.goal_id,
        todo_id=target_id,
        status="deferred" if dry_run else None,
        include_archived=not dry_run,
    )
    if not isinstance(current, Mapping):
        return None
    effective_runtime = _source_runtime_root(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=runtime_root_arg,
        goal_id=settlement_identity.goal_id,
    )
    if not dry_run and _is_published_replan_successor_candidate(
        current,
        replan_obligation_id=settlement_identity.replan_obligation_id,
        include_archived=True,
    ):
        resolved_oid = _requested_outcome_id_from_journal_or_locator(
            effective_runtime,
            settlement_identity=settlement_identity,
            todo_id=target_id,
            turn_key=turn_key,
            explicit_outcome_id=requested_outcome_id,
            preloaded_journal=committed_journal,
        )
        return _finalize_published_replan_successor_outcome_binding(
            registry_path=registry_path,
            runtime_root=runtime_root,
            effective_runtime=effective_runtime,
            runtime_root_arg=runtime_root_arg,
            settlement_identity=settlement_identity,
            target_id=target_id,
            turn_key=turn_key,
            resolved_oid=resolved_oid,
            todo_changed=False,
            todo_opened=(
                current.get("status") == "open"
                and current.get("archive_state") != "archive"
            ),
        )
    host_result = committed_journal.get("host_result")
    if not expected_provider_revision or not matches_staged_successor(
        current, host_result.get("replan_successor") if isinstance(host_result, Mapping) else None,
        agent_id=settlement_identity.agent_id, replan_obligation_id=settlement_identity.replan_obligation_id,
    ):
        return None
    resolved_oid = (
        None
        if dry_run
        else _requested_outcome_id_from_journal_or_locator(
            effective_runtime,
            settlement_identity=settlement_identity,
            todo_id=target_id,
            turn_key=turn_key,
            explicit_outcome_id=requested_outcome_id,
            preloaded_journal=committed_journal,
        )
    )
    try:
        result = update_goal_todo(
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
            update_expected_provider_revision=expected_provider_revision,
            dry_run=dry_run,
            require_active_goal=True,
        )
    except LocalCoordinationAuthorityUnavailable as exc:
        if exc.code in {
            "goal_stopped",
            "authority_source_changed",
            "provider_revision_mismatch",
            "coordination_operation_identity_mismatch",
        }:
            return None
        raise
    if not dry_run and isinstance(result, Mapping) and result.get("ok") is True and (
        result.get("changed") is True or result.get("status") in {"applied", "recovered", "replayed"}
    ):
        return _finalize_published_replan_successor_outcome_binding(
            registry_path=registry_path,
            runtime_root=runtime_root,
            effective_runtime=effective_runtime,
            runtime_root_arg=runtime_root_arg,
            settlement_identity=settlement_identity,
            target_id=target_id,
            turn_key=turn_key,
            resolved_oid=resolved_oid,
            todo_changed=bool(result.get("changed")),
            todo_opened=True,
            base_result=result,
        )
    return result


def _lookup_candidate_origin_journal(
    runtime_root: Path,
    *,
    goal_id: str,
    todo_id: str,
    candidate: Mapping[str, Any],
    fallback_agent_id: str | None = None,
) -> tuple[dict[str, Any], SettlementIdentity, str] | None:
    agent_id = str(fallback_agent_id or candidate.get("claimed_by") or "")
    obligation_id = str(candidate.get("replan_obligation_id") or "")
    if not agent_id or not obligation_id:
        return None
    turn_key = _load_replan_successor_turn_locator(
        runtime_root,
        goal_id=goal_id,
        todo_id=todo_id,
        agent_id=agent_id,
        replan_obligation_id=obligation_id,
    )
    if turn_key is None:
        return None
    try:
        journal = load_turn_journal(
            turn_journal_path(runtime_root, goal_id=goal_id, turn_key=turn_key)
        )
    except (OSError, ValueError):
        return None
    if not isinstance(journal, dict) or journal.get("status") != "committed":
        return None
    if str(journal.get("turn_key") or "") != turn_key:
        return None
    plan = journal.get("plan")
    tx = plan.get("transaction") if isinstance(plan, Mapping) else None
    sp = tx.get("settlement_plan") if isinstance(tx, Mapping) else None
    raw_id = sp.get("identity") if isinstance(sp, Mapping) else None
    if not isinstance(raw_id, Mapping):
        return None
    if (
        str(raw_id.get("goal_id") or "") != goal_id
        or str(raw_id.get("agent_id") or "") != agent_id
        or raw_id.get("replan_obligation_id") != obligation_id
        or str(raw_id.get("todo_id") or "")
    ):
        return None
    identity = SettlementIdentity(
        goal_id=goal_id,
        agent_id=agent_id,
        todo_id="",
        turn_instance_id=str(raw_id.get("turn_instance_id") or ""),
        replan_obligation_id=obligation_id,
        request_subject=(
            dict(raw_id["request_subject"])
            if isinstance(raw_id.get("request_subject"), Mapping)
            else None
        ),
    )
    if staged_successor_todo_id(identity) != todo_id:
        return None
    return journal, identity, turn_key


def _journal_goal_ref(
    journal: Mapping[str, Any], override: Mapping[str, object] | None = None,
) -> Mapping[str, object] | None:
    if override is not None:
        return override
    plan = journal.get("plan")
    raw_ref = plan.get("goal_ref") if isinstance(plan, Mapping) else None
    return raw_ref if isinstance(raw_ref, Mapping) else None


def reconcile_settled_replan_successors(
    *,
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
    goal_id: str | None,
    agent_id: str | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> list[str]:
    """Durably publish staged successors or repair pending outcome links on already-published successors."""
    active, effective_runtime = _active_goal_runtime(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=runtime_root_arg,
        goal_id=goal_id,
    )
    if not active or not goal_id or not local_authority_is_promoted(runtime_root=effective_runtime, goal_id=goal_id):
        return []
    listed = list_goal_todos(
        registry_path=registry_path,
        runtime_root_arg=runtime_root_arg or str(effective_runtime),
        goal_id=goal_id,
        role="agent",
        status="deferred",
        agent_id=agent_id,
        read_scope="active",
        include_acceptance=False,
    )
    candidates_by_id: dict[str, Mapping[str, Any]] = {
        str(t["todo_id"]): t
        for t in (listed.get("todos") or [])
        if is_staged_deferred_candidate(t)
        and t.get("todo_id")
        and (agent_id is None or t.get("claimed_by") == agent_id)
    }
    locator_agent_by_id: dict[str, str] = {}
    try:
        locator_dir = effective_runtime / "goals" / validate_goal_id_path_segment(goal_id) / "replan-successors"
    except ValueError:
        locator_dir = None
    if locator_dir is not None and locator_dir.is_dir() and not locator_dir.is_symlink():
        for loc_file in sorted(locator_dir.glob("*.json")):
            if loc_file.is_symlink() or not loc_file.is_file():
                continue
            loc_todo_id = loc_file.stem
            if loc_todo_id in candidates_by_id:
                continue
            loc_doc = _load_replan_successor_locator_doc(
                effective_runtime, goal_id=goal_id, todo_id=loc_todo_id,
            )
            if loc_doc is None:
                continue
            loc_agent_id = str(loc_doc["agent_id"])
            if agent_id is not None and loc_agent_id != agent_id:
                continue
            published_todo, _ = _read_candidate_todo_with_revision(
                registry_path=registry_path,
                runtime_root=effective_runtime,
                runtime_root_arg=runtime_root_arg or str(effective_runtime),
                goal_id=goal_id,
                todo_id=loc_todo_id,
                status=None,
                include_archived=True,
            )
            if _is_published_replan_successor_candidate(
                published_todo,
                replan_obligation_id=str(loc_doc["replan_obligation_id"]),
                include_archived=True,
            ):
                assert isinstance(published_todo, Mapping)
                candidates_by_id[loc_todo_id] = published_todo
                locator_agent_by_id[loc_todo_id] = loc_agent_id
    if not candidates_by_id:
        return []
    published: list[str] = []
    for expected_id, candidate in candidates_by_id.items():
        origin = _lookup_candidate_origin_journal(
            effective_runtime,
            goal_id=goal_id,
            todo_id=expected_id,
            candidate=candidate,
            fallback_agent_id=locator_agent_by_id.get(expected_id),
        )
        if origin is None:
            continue
        journal, identity, turn_key = origin
        res = publish_settled_replan_successor(
            registry_path=registry_path,
            runtime_root=effective_runtime,
            runtime_root_arg=runtime_root_arg,
            settlement_identity=identity,
            selected_todo={},
            turn_key=turn_key,
            goal_ref=_journal_goal_ref(journal, goal_ref),
            todo_id=expected_id,
            preloaded_journal=journal,
            dry_run=False,
        )
        if res and res.get("changed") is True:
            published.append(expected_id)
    return published


def _settled_unpublished_ready_ids(
    *,
    candidates_by_id: Mapping[str, Mapping[str, Any]],
    runtime_root: Path,
    registry_path: Path,
    goal_id: str,
) -> set[str]:
    ready_ids: set[str] = set()
    for expected_id, candidate in candidates_by_id.items():
        origin = _lookup_candidate_origin_journal(
            runtime_root,
            goal_id=goal_id,
            todo_id=expected_id,
            candidate=candidate,
        )
        if origin is None:
            continue
        journal, identity, turn_key = origin
        res = publish_settled_replan_successor(
            registry_path=registry_path,
            runtime_root=runtime_root,
            runtime_root_arg=str(runtime_root),
            settlement_identity=identity,
            selected_todo={},
            turn_key=turn_key,
            goal_ref=_journal_goal_ref(journal),
            todo_id=expected_id,
            preloaded_journal=journal,
            dry_run=True,
        )
        if res and res.get("changed") is True:
            ready_ids.add(expected_id)
    return ready_ids


def is_settled_unpublished_replan_successor_todo(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    todo_id: str,
) -> bool:
    """Return True when one deferred candidate has a committed replan Turn not yet published."""
    if not todo_id:
        return False
    active, effective_runtime = _active_goal_runtime(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=str(runtime_root),
        goal_id=goal_id,
    )
    if not active:
        return False
    todo = _read_candidate_todo(
        registry_path=registry_path,
        runtime_root=effective_runtime,
        runtime_root_arg=str(effective_runtime),
        goal_id=goal_id,
        todo_id=todo_id,
    )
    if not is_staged_deferred_candidate(todo):
        return False
    assert todo is not None
    return todo_id in _settled_unpublished_ready_ids(
        candidates_by_id={todo_id: todo},
        runtime_root=effective_runtime,
        registry_path=registry_path,
        goal_id=goal_id,
    )


def projected_settled_unpublished_selected_todo_context_result(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    todo_id: str,
) -> dict[str, Any] | None:
    """Build a read-only open Todo context payload for a settled-unpublished successor."""
    if not todo_id:
        return None
    active, effective_runtime = _active_goal_runtime(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=str(runtime_root),
        goal_id=goal_id,
    )
    if not active or not local_authority_is_promoted(runtime_root=effective_runtime, goal_id=goal_id):
        return None
    listed = list_goal_todos(
        registry_path=registry_path,
        runtime_root_arg=str(effective_runtime),
        goal_id=goal_id,
        role="agent",
        status="deferred",
        todo_id=todo_id,
        read_scope="active",
        include_acceptance=False,
    )
    raw = listed.get("todo")
    if not is_staged_deferred_candidate(raw):
        return None
    assert isinstance(raw, Mapping)
    if todo_id not in _settled_unpublished_ready_ids(
        candidates_by_id={todo_id: raw},
        runtime_root=effective_runtime,
        registry_path=registry_path,
        goal_id=goal_id,
    ):
        return None
    projected_todo = {**dict(raw), "status": "open", "done": False, "resume_when": None}
    summary_items = (
        canonical_todo_summary_fields([projected_todo])
        .get("agent_todos", {})
        .get("items")
        or []
    )
    if summary_items and isinstance(summary_items[0], Mapping) and summary_items[0].get("content_revision"):
        projected_todo["content_revision"] = summary_items[0]["content_revision"]
    raw_authority_read = listed.get("authority_read")
    authority_read: Mapping[str, Any] = raw_authority_read if isinstance(raw_authority_read, Mapping) else {}
    source_authority = authority_read.get("source_authority") or listed.get("source")
    return {
        "ok": True,
        "matched": True,
        "ambiguous": False,
        "todo": projected_todo,
        "source": source_authority,
        "authority_read": {
            "source_authority": source_authority,
            "provider_revision": authority_read.get("provider_revision"),
            "decision_read_from_provider": True,
            "legacy_fallback_used": False,
        },
    }


def project_settled_unpublished_replan_todo_fields(
    *,
    canonical: Mapping[str, Any],
    runtime_root: Path,
    registry_path: Path | None,
    goal_id: str,
    rollout_events: Any,
) -> dict[str, Any]:
    """Read-only projection opening settled-but-unpublished staged replan successors in memory."""
    rows = canonical.get("todo_contract_rows") if "todo_contract_rows" in canonical else canonical.get("todos")
    if registry_path is None or not any(
        is_staged_deferred_candidate(row) for row in (rows or [])
    ):
        return dict(canonical["_todo_fields"])
    active, effective_runtime = _active_goal_runtime(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=str(runtime_root),
        goal_id=goal_id,
    )
    if not active:
        return dict(canonical["_todo_fields"])
    full_todos = (
        list(canonical["todos"])
        if "todos" in canonical
        else list(
            read_canonical_todos_if_promoted(
                runtime_root=effective_runtime, goal_id=goal_id, include_summary=False,
            ).get("todos")
            or []
        )
    )
    candidates_by_id = {
        str(t["todo_id"]): t
        for t in full_todos
        if is_staged_deferred_candidate(t) and t.get("todo_id")
    }
    if not candidates_by_id:
        return dict(canonical["_todo_fields"])
    ready_ids = _settled_unpublished_ready_ids(
        candidates_by_id=candidates_by_id,
        runtime_root=effective_runtime,
        registry_path=registry_path,
        goal_id=goal_id,
    )
    if not ready_ids:
        return dict(canonical["_todo_fields"])
    projected = [
        (
            {**dict(t), "status": "open", "done": False, "resume_when": None}
            if isinstance(t, Mapping) and str(t.get("todo_id") or "") in ready_ids
            else dict(t)
        )
        for t in full_todos
    ]
    projected_acceptance = _project_ready_successors_into_acceptance_contract(
        canonical.get("goal_acceptance_contract"),
        ready_candidates={tid: candidates_by_id[tid] for tid in ready_ids if tid in candidates_by_id},
        runtime_root=effective_runtime,
        goal_id=goal_id,
    )
    return canonical_todo_summary_fields(
        projected,
        rollout_events=rollout_events,
        goal_acceptance_contract=projected_acceptance,
        goal_acceptance_work_guards=canonical.get("goal_acceptance_work_guards"),
    )


def _project_ready_successors_into_acceptance_contract(
    raw_contract: Any,
    *,
    ready_candidates: Mapping[str, Mapping[str, Any]],
    runtime_root: Path,
    goal_id: str,
) -> Any:
    if not isinstance(raw_contract, Mapping) or not ready_candidates:
        return raw_contract
    reqs = raw_contract.get("outcome_requirements")
    if not isinstance(reqs, Mapping):
        return raw_contract
    raw_outcomes = reqs.get("outcomes")
    if not isinstance(raw_outcomes, list) or not raw_outcomes:
        return raw_contract
    outcomes = [dict(o) for o in raw_outcomes if isinstance(o, Mapping)]
    gaps = [dict(g) for g in (reqs.get("acceptance_gaps") or []) if isinstance(g, Mapping)]
    covered_outcome_ids: set[str] = set()
    for todo_id, candidate in ready_candidates.items():
        agent_id = str(candidate.get("claimed_by") or "")
        obligation_id = str(candidate.get("replan_obligation_id") or "")
        if not agent_id or not obligation_id:
            continue
        origin = _lookup_candidate_origin_journal(
            runtime_root, goal_id=goal_id, todo_id=todo_id, candidate=candidate,
        )
        if origin is None:
            continue
        origin_journal, identity, turn_key = origin
        requested_oid = _requested_outcome_id_from_journal_or_locator(
            runtime_root,
            settlement_identity=identity,
            todo_id=todo_id,
            turn_key=turn_key,
            preloaded_journal=origin_journal,
        )
        target_ids = _select_outcome_ids_for_successor(
            outcomes=outcomes,
            gaps=gaps,
            agent_id=agent_id,
            requested_outcome_id=requested_oid,
        )
        for oid in target_ids:
            for outcome in outcomes:
                if outcome.get("id") != oid:
                    continue
                if requested_oid and outcome.get("owner_agent_id") != agent_id:
                    continue
                todo_ids = [str(tid) for tid in (outcome.get("todo_ids") or [])]
                if todo_id not in todo_ids:
                    outcome["todo_ids"] = [*todo_ids, todo_id]
                todo_states = [dict(ts) for ts in (outcome.get("todo_states") or []) if isinstance(ts, Mapping)]
                if not any(ts.get("todo_id") == todo_id for ts in todo_states):
                    outcome["todo_states"] = [*todo_states, {"todo_id": todo_id, "status": "open"}]
                else:
                    outcome["todo_states"] = [
                        ({**ts, "status": "open"} if ts.get("todo_id") == todo_id else ts)
                        for ts in todo_states
                    ]
                covered_outcome_ids.add(oid)
    if not covered_outcome_ids:
        return raw_contract
    next_gaps = [
        g
        for g in gaps
        if not (g.get("kind") == "goal_outcome_uncovered" and str(g.get("outcome_id") or "") in covered_outcome_ids)
    ]
    return {
        **dict(raw_contract),
        "outcome_requirements": {
            **dict(reqs),
            "outcomes": outcomes,
            "acceptance_gaps": next_gaps,
        },
    }

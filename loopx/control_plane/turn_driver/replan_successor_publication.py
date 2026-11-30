"""Shared control-plane owner for proof-gated replan successor publication and recovery."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
import hashlib
from pathlib import Path
from typing import Any

from ..coordination.local_authority import (
    LocalCoordinationAuthorityRejection,
    canonical_todo_summary_fields,
    local_authority_is_promoted,
    read_canonical_todos_if_promoted,
)
from ..goals.activation import goal_is_stopped
from ..goals.state_resolution import resolve_goal_state
from ..hook_runtime.request_scope import current_hook_registry_snapshots, load_scoped_registry
from ..projects.registry_codec import load_registry
from ..quota.settlement import SettlementIdentity, read_heartbeat_settlement
from ..runtime.runtime_projection_route import resolve_goal_source_runtime_route
from ..todos.list_readback import list_goal_todos
from ..todos.mutation_api import update_goal_todo
from .journal_store import load_turn_journal, turn_journal_path

STAGED_REPLAN_SUCCESSOR_RESUME_WHEN = "resume_at:9999-12-31T23:59:59Z"


def staged_successor_todo_id(settlement_identity: SettlementIdentity) -> str:
    """Return the deterministic Todo ID minted for a staged replan successor."""
    operation_id = f"turn-replan-successor:{settlement_identity.effect_id}"
    return "todo_" + hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:24]


def has_committed_replan_settlement_proof(
    *,
    runtime_root: Path,
    registry_path: Path | None,
    settlement_identity: SettlementIdentity,
    turn_key: str,
    goal_ref: Mapping[str, object] | None,
) -> bool:
    """Verify both Turn journal commit status and durable settlement receipts."""
    if not settlement_identity.replan_obligation_id or settlement_identity.todo_id or not turn_key:
        return False
    journal = load_turn_journal(
        turn_journal_path(runtime_root, goal_id=settlement_identity.goal_id, turn_key=turn_key)
    )
    if not isinstance(journal, Mapping) or journal.get("status") != "committed":
        return False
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
    return (
        readback is not None
        and readback.settlement.failure is None
        and readback.settlement.value is not None
        and readback.writeback_run is not None
        and readback.writeback_event is not None
        and readback.spend_event is not None
    )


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


def _read_candidate_todo(
    *,
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
    goal_id: str,
    todo_id: str,
) -> Mapping[str, Any] | None:
    if not todo_id:
        return None
    listed = list_goal_todos(
        registry_path=registry_path,
        goal_id=goal_id,
        role="agent",
        status="deferred",
        todo_id=todo_id,
        runtime_root_arg=runtime_root_arg,
        read_scope="active",
        include_acceptance=False,
    )
    todo = listed.get("todo")
    if isinstance(todo, Mapping):
        return todo if todo.get("todo_id") == todo_id and todo.get("archive_state") != "archive" else None
    todos = listed.get("todos") or []
    return next(
        (
            t
            for t in todos
            if isinstance(t, Mapping) and t.get("todo_id") == todo_id and t.get("archive_state") != "archive"
        ),
        None,
    )


def _is_staged_deferred_candidate(todo: Mapping[str, Any] | None) -> bool:
    return (
        isinstance(todo, Mapping)
        and todo.get("role") == "agent"
        and todo.get("status") == "deferred"
        and todo.get("archive_state") != "archive"
        and todo.get("resume_when") == STAGED_REPLAN_SUCCESSOR_RESUME_WHEN
        and bool(todo.get("replan_obligation_id"))
        and bool(todo.get("claimed_by"))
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
    dry_run: bool = False,
) -> dict[str, Any] | None:
    """Promote a staged deferred successor to runnable open once Turn settlement commits."""
    if selected_todo.get("todo_id") or not has_committed_replan_settlement_proof(
        runtime_root=runtime_root,
        registry_path=registry_path,
        settlement_identity=settlement_identity,
        turn_key=turn_key,
        goal_ref=goal_ref,
    ):
        return None
    target_id = todo_id or staged_successor_todo_id(settlement_identity)
    current = _read_candidate_todo(
        registry_path=registry_path,
        runtime_root=runtime_root,
        runtime_root_arg=runtime_root_arg,
        goal_id=settlement_identity.goal_id,
        todo_id=target_id,
    )
    if (
        not isinstance(current, Mapping)
        or current.get("status") != "deferred"
        or current.get("resume_when") != STAGED_REPLAN_SUCCESSOR_RESUME_WHEN
    ):
        return None
    try:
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
            dry_run=dry_run,
            require_active_goal=True,
        )
    except LocalCoordinationAuthorityRejection as exc:
        if dry_run and exc.code == "coordination_operation_identity_mismatch":
            return None
        if exc.code in {"goal_stopped", "authority_source_changed"}:
            return None
        raise


def _iter_committed_replan_journals(
    runtime_root: Path, goal_id: str,
) -> Iterator[tuple[dict[str, Any], SettlementIdentity, str]]:
    turns_dir = runtime_root / "goals" / goal_id / "turns"
    if not turns_dir.is_dir():
        return
    for path in sorted(turns_dir.glob("*.json")):
        try:
            journal = load_turn_journal(path)
        except (OSError, ValueError):
            continue
        if not isinstance(journal, dict) or journal.get("status") != "committed":
            continue
        plan = journal.get("plan")
        tx = plan.get("transaction") if isinstance(plan, Mapping) else None
        sp = tx.get("settlement_plan") if isinstance(tx, Mapping) else None
        raw_id = sp.get("identity") if isinstance(sp, Mapping) else None
        if not isinstance(raw_id, Mapping):
            continue
        turn_key = str(journal.get("turn_key") or "")
        replan_obligation_id = raw_id.get("replan_obligation_id")
        todo_id = str(raw_id.get("todo_id") or "")
        if (
            str(raw_id.get("goal_id") or "") != goal_id
            or not isinstance(replan_obligation_id, str)
            or not replan_obligation_id
            or todo_id
            or not turn_key
        ):
            continue
        identity = SettlementIdentity(
            goal_id=goal_id,
            agent_id=str(raw_id.get("agent_id") or ""),
            todo_id="",
            turn_instance_id=str(raw_id.get("turn_instance_id") or ""),
            replan_obligation_id=replan_obligation_id,
            request_subject=(
                dict(raw_id["request_subject"])
                if isinstance(raw_id.get("request_subject"), Mapping)
                else None
            ),
        )
        yield journal, identity, turn_key


def _matching_candidate(
    candidates_by_id: Mapping[str, Mapping[str, Any]],
    identity: SettlementIdentity,
) -> tuple[str, Mapping[str, Any]] | None:
    expected_id = staged_successor_todo_id(identity)
    candidate = candidates_by_id.get(expected_id)
    if (
        candidate is None
        or candidate.get("claimed_by") != identity.agent_id
        or candidate.get("replan_obligation_id") != identity.replan_obligation_id
    ):
        return None
    return expected_id, candidate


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
    """Durably publish any staged successors whose originating replan Turn already committed."""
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
    candidates_by_id = {
        str(t["todo_id"]): t
        for t in (listed.get("todos") or [])
        if _is_staged_deferred_candidate(t)
        and t.get("todo_id")
        and (agent_id is None or t.get("claimed_by") == agent_id)
    }
    if not candidates_by_id:
        return []
    published: list[str] = []
    for journal, identity, turn_key in _iter_committed_replan_journals(effective_runtime, goal_id):
        matched = _matching_candidate(candidates_by_id, identity)
        if matched is None:
            continue
        expected_id, _ = matched
        res = publish_settled_replan_successor(
            registry_path=registry_path,
            runtime_root=effective_runtime,
            runtime_root_arg=runtime_root_arg,
            settlement_identity=identity,
            selected_todo={},
            turn_key=turn_key,
            goal_ref=_journal_goal_ref(journal, goal_ref),
            todo_id=expected_id,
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
    for journal, identity, turn_key in _iter_committed_replan_journals(runtime_root, goal_id):
        matched = _matching_candidate(candidates_by_id, identity)
        if matched is None:
            continue
        expected_id, _ = matched
        res = publish_settled_replan_successor(
            registry_path=registry_path,
            runtime_root=runtime_root,
            runtime_root_arg=str(runtime_root),
            settlement_identity=identity,
            selected_todo={},
            turn_key=turn_key,
            goal_ref=_journal_goal_ref(journal),
            todo_id=expected_id,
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
    if not _is_staged_deferred_candidate(todo):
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
    if not _is_staged_deferred_candidate(raw):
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
    authority_read = listed.get("authority_read") if isinstance(listed.get("authority_read"), Mapping) else {}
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
        isinstance(r, Mapping)
        and r.get("role") == "agent"
        and r.get("status") == "deferred"
        and r.get("archive_state") != "archive"
        for r in (rows or [])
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
        if _is_staged_deferred_candidate(t) and t.get("todo_id")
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
    return canonical_todo_summary_fields(
        projected,
        rollout_events=rollout_events,
        goal_acceptance_contract=canonical.get("goal_acceptance_contract"),
        goal_acceptance_work_guards=canonical.get("goal_acceptance_work_guards"),
    )

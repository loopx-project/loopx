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
from .journal_store import TURN_KEY_RE, load_turn_journal, turn_journal_path

STAGED_REPLAN_SUCCESSOR_RESUME_WHEN = "resume_at:9999-12-31T23:59:59Z"
REPLAN_SUCCESSOR_LOCATOR_SCHEMA_VERSION = "loopx_replan_successor_locator_v0"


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
    payload = {
        "schema_version": REPLAN_SUCCESSOR_LOCATOR_SCHEMA_VERSION,
        "goal_id": settlement_identity.goal_id,
        "agent_id": settlement_identity.agent_id,
        "todo_id": todo_id,
        "turn_key": turn_key,
        "replan_obligation_id": settlement_identity.replan_obligation_id,
        "turn_instance_id": settlement_identity.turn_instance_id,
    }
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


def _load_replan_successor_turn_locator(
    runtime_root: Path,
    *,
    goal_id: str,
    todo_id: str,
    agent_id: str,
    replan_obligation_id: str,
) -> str | None:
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
    if (
        doc.get("schema_version") != REPLAN_SUCCESSOR_LOCATOR_SCHEMA_VERSION
        or doc.get("goal_id") != goal_id
        or doc.get("todo_id") != todo_id
        or doc.get("agent_id") != agent_id
        or doc.get("replan_obligation_id") != replan_obligation_id
        or not isinstance(turn_key, str)
        or not TURN_KEY_RE.fullmatch(turn_key)
    ):
        return None
    return turn_key


def _read_candidate_todo_with_revision(
    *,
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
    goal_id: str,
    todo_id: str,
) -> tuple[Mapping[str, Any] | None, str | None]:
    if not todo_id:
        return None, None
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
    authority_read = listed.get("authority_read")
    provider_revision = (
        authority_read.get("provider_revision")
        if isinstance(authority_read, Mapping) and isinstance(authority_read.get("provider_revision"), str)
        else None
    )
    todo = listed.get("todo")
    if isinstance(todo, Mapping):
        matched = todo if todo.get("todo_id") == todo_id and todo.get("archive_state") != "archive" else None
        return matched, provider_revision
    todos = listed.get("todos") or []
    matched = next(
        (
            t
            for t in todos
            if isinstance(t, Mapping) and t.get("todo_id") == todo_id and t.get("archive_state") != "archive"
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
    current, expected_provider_revision = _read_candidate_todo_with_revision(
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
        or not expected_provider_revision
    ):
        return None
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
        remove_replan_successor_turn_locator(
            registry_path=registry_path,
            runtime_root=runtime_root,
            runtime_root_arg=runtime_root_arg,
            goal_id=settlement_identity.goal_id,
            todo_id=target_id,
        )
    return result


def _lookup_candidate_origin_journal(
    runtime_root: Path,
    *,
    goal_id: str,
    todo_id: str,
    candidate: Mapping[str, Any],
) -> tuple[dict[str, Any], SettlementIdentity, str] | None:
    agent_id = str(candidate.get("claimed_by") or "")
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
    for expected_id, candidate in candidates_by_id.items():
        origin = _lookup_candidate_origin_journal(
            effective_runtime,
            goal_id=goal_id,
            todo_id=expected_id,
            candidate=candidate,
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

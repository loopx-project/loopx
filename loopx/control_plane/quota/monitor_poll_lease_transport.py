"""Monitor-poll transport, target/receipt/index lookup, and lease-proof helpers.

The coordination writer and TypeScript Effect runtime remain the semantic
authority for lease admission, CAS, and commit transitions. This sibling module
owns shared wire/payload coercion, run-index & receipt lookup, target/due
resolution, observation/commit request codecs, status reload, provider
writeback transport, and read-only lease-proof transport.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from ..runtime.json_clone import clone_json_mapping
import hashlib
import json
from pathlib import Path
import uuid

from ...turn_identity import normalize_turn_instance_id
from ..scheduler.monitor_poll_writeback import (
    resolve_monitor_todo_item,
    write_monitor_poll_todo_state,
)
from ..scheduler.monitor_todo import monitor_todo_is_due
from ..todos.contract import (
    normalize_todo_claimed_by,
    normalize_todo_id,
    normalize_todo_resume_when,
)
from ..todos.todo_semantics import todo_item_task_class
from .decision_summary import quota_decision_agent_id
from .error_codes import QuotaCommandValidationError
from .quota_regular_file_io import (
    hash_regular_file_sha256,
    read_regular_file_text,
)

Payload = dict[str, object]
PayloadView = Mapping[str, object]

QUOTA_MONITOR_POLL_CLASSIFICATION = "quota_monitor_poll"
QUOTA_MONITOR_POLL_COMMIT_REQUEST_SCHEMA = (
    "loopx_quota_monitor_poll_commit_request_v0"
)
_MAX_MONITOR_POLL_INDEX_BYTES = 64 * 1024 * 1024
_MAX_MONITOR_POLL_RECEIPT_BYTES = 4 * 1024 * 1024


def _mapping(value: object) -> Payload:
    return {str(key): entry for key, entry in value.items()} if isinstance(value, Mapping) else {}


def _clean_text(value: object) -> str | None:
    return str(value or "").strip() or None


def _opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _opt_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _str_list(value: object) -> list[str]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [str(item) for item in value]
    return []


def _list_items(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def _normalized_poll_targets(
    *,
    todo_id: str | None,
    target_key: str | None,
    result_hash: str | None,
    turn_instance_id: str | None,
) -> tuple[str | None, str | None, str | None, str | None]:
    return (
        normalize_todo_id(todo_id) if todo_id else None,
        _clean_text(target_key),
        _clean_text(result_hash),
        normalize_turn_instance_id(turn_instance_id),
    )


def _monitor_poll_receipt_path(runtime_root: Path, goal_id: str, effect_id: str) -> Path:
    return (
        runtime_root / "goals" / goal_id / "runs" / ".transactions"
        / "quota-monitor-poll" / f"{hashlib.sha256(effect_id.encode()).hexdigest()[:24]}.json"
    )


def _index_digest(index_path: Path) -> str | None:
    digest = hash_regular_file_sha256(
        index_path,
        label="monitor poll run index",
        allow_hard_links=False,
        missing_ok=True,
    )
    return None if digest is None else f"sha256:{digest}"


def _find_monitor_poll_turn(
    index_path: Path,
    *,
    goal_id: str,
    agent_id: str | None,
    turn_instance_id: str,
    todo_id: str | None = None,
    target_key: str | None = None,
    goal_ref: PayloadView | None = None,
) -> Payload | None:
    normalized_todo_id = normalize_todo_id(todo_id) if todo_id else None
    normalized_target_key = _clean_text(target_key)
    expected_goal_ref = _mapping(goal_ref) if goal_ref is not None else None
    try:
        raw = read_regular_file_text(
            index_path,
            max_bytes=_MAX_MONITOR_POLL_INDEX_BYTES,
            label="monitor poll run index",
            allow_hard_links=False,
            missing_ok=True,
        )
    except (OSError, UnicodeDecodeError):
        return None
    if raw is None:
        return None
    lines = raw.split("\n")
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        if (
            row.get("classification") == QUOTA_MONITOR_POLL_CLASSIFICATION
            and str(row.get("goal_id") or "") == goal_id
            and str(row.get("agent_id") or "") == agent_id
            and str(row.get("turn_instance_id") or "") == turn_instance_id
            and (
                row.get("goal_ref") == expected_goal_ref
                if expected_goal_ref is not None
                else "goal_ref" not in row
            )
            and (
                normalized_todo_id is None
                or normalize_todo_id(row.get("todo_id")) == normalized_todo_id
            )
            and (
                normalized_target_key is None
                or _clean_text(row.get("target_key")) == normalized_target_key
            )
        ):
            return _mapping(row)
    return None


def find_quota_monitor_poll_turn(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str | None,
    turn_instance_id: str,
    todo_id: str | None = None,
    target_key: str | None = None,
    goal_ref: PayloadView | None = None,
) -> Payload | None:
    """Return the latest matching monitor observation for one heartbeat turn."""

    normalized_turn_id = normalize_turn_instance_id(turn_instance_id)
    if not normalized_turn_id:
        return None
    return _find_monitor_poll_turn(
        runtime_root / "goals" / goal_id / "runs" / "index.jsonl",
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id=normalized_turn_id,
        todo_id=todo_id,
        target_key=target_key,
        goal_ref=goal_ref,
    )


def _persisted_monitor_effect_id(record: PayloadView | None) -> str | None:
    if not isinstance(record, Mapping):
        return None
    metadata = record.get("quota_monitor_poll_commit")
    if not isinstance(metadata, Mapping):
        return None
    return _clean_text(metadata.get("effect_id"))


def _monitor_poll_effect_id(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str | None,
    turn_instance_id: str | None,
    todo_id: str | None,
    target_key: str | None,
    goal_ref: PayloadView | None,
) -> str:
    if not turn_instance_id:
        return f"quota-monitor-poll:{goal_id}:{uuid.uuid4().hex}"

    # Reuse a shipped turn-only receipt for an exact monitor identity. This
    # preserves crash recovery across upgrades while allowing later monitors
    # in the same settlement Turn to receive their own effect identity.
    existing = find_quota_monitor_poll_turn(
        runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id=turn_instance_id,
        todo_id=todo_id,
        target_key=None if todo_id else target_key,
        goal_ref=goal_ref,
    )
    existing_effect_id = _persisted_monitor_effect_id(existing)
    if existing_effect_id:
        return existing_effect_id

    base = f"quota-monitor-poll:{goal_id}:{agent_id}:{turn_instance_id}"
    if todo_id:
        return f"{base}:todo:{todo_id}"
    if target_key:
        target_digest = hashlib.sha256(target_key.encode("utf-8")).hexdigest()
        return f"{base}:target:sha256:{target_digest}"
    return base


def resolve_due_monitor_candidate(
    *,
    registry_path: Path | None,
    runtime_root: Path | None,
    goal_id: str,
    todo_id: str | None,
    target_key: str | None,
    selection_identity: Payload | None = None,
) -> Payload:
    if registry_path is None or not (todo_id or target_key):
        return {}
    try:
        item = resolve_monitor_todo_item(
            registry_path=registry_path,
            goal_id=goal_id,
            runtime_root=runtime_root,
            todo_id=todo_id,
            target_key=target_key,
        )
    except ValueError:
        return {}
    resume_when = normalize_todo_resume_when(item.get("resume_when"))
    if resume_when and item.get("resume_ready") is None:
        from ..todos.list_readback import list_goal_todos

        # Target selection returns the stored Todo, where readiness may not be
        # materialized. Read the canonical evaluation for that same target.
        selected_id = normalize_todo_id(item.get("todo_id"))
        if selected_id is None:
            return {}
        evaluated = list_goal_todos(
            registry_path=registry_path,
            goal_id=goal_id,
            role="agent",
            todo_id=selected_id,
            runtime_root_arg=str(runtime_root) if runtime_root else None,
        ).get("todo")
        if (
            not isinstance(evaluated, dict)
            or evaluated.get("todo_id") != selected_id
            or evaluated.get("target_key") != item.get("target_key")
            or evaluated.get("archive_state") == "archive"
            or normalize_todo_resume_when(evaluated.get("resume_when")) != resume_when
        ):
            return {}
        item = evaluated
    if not monitor_todo_is_due(item):
        return {}
    if selection_identity is not None:
        # Reuse the scheduler's scoped selection on the exact source record.
        # A registry deadline alone cannot establish capability or eligibility.
        from ..todos.quota_selection import project_quota_planning

        selection = project_quota_planning(
            {}, all_open_items=[item], source_open_count=1, agent_identity=selection_identity,
            filter_user_gate_blocks_agent=False,
            available_capabilities=selection_identity.get("runtime_available_capabilities"),
        )
        if not selection["lanes"]["monitor_due_items"]:
            return {}
    return {
        "due": True,
        "todo_id": normalize_todo_id(item.get("todo_id")),
        "target_key": _clean_text(item.get("target_key")),
        "task_class": todo_item_task_class(item),
        "claimed_by": normalize_todo_claimed_by(item.get("claimed_by")),
    }


def resolve_monitor_poll_target(
    *,
    registry_path: Path | None,
    runtime_root: Path | None,
    goal_id: str,
    target_key: str | None,
    before: PayloadView,
    turn_instance_id: str | None,
    execute: bool,
    goal_ref: PayloadView | None,
) -> tuple[str | None, str | None]:
    due = resolve_due_monitor_candidate(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        todo_id=None,
        target_key=target_key,
    )
    if due:
        return normalize_todo_id(due["todo_id"]), None
    if not execute or runtime_root is None or not turn_instance_id or not target_key or registry_path is None:
        return None, None
    try:
        item = resolve_monitor_todo_item(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            target_key=target_key,
        )
    except ValueError:
        return None, None
    todo_id = normalize_todo_id(item.get("todo_id"))
    agent_id = quota_decision_agent_id(_mapping(before))
    normalized_turn_id = normalize_turn_instance_id(turn_instance_id)
    effect_id = _monitor_poll_effect_id(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id=normalized_turn_id,
        todo_id=todo_id,
        target_key=target_key,
        goal_ref=goal_ref,
    )
    expected_effect = f"quota-monitor-poll:{goal_id}:{agent_id}:{normalized_turn_id}:todo:{todo_id}"
    if effect_id != expected_effect:
        # Historical target/turn-only effects can have a null Todo on the wire.
        # The provider's resolved Todo cannot rewrite their frozen fingerprint.
        return None, None
    # Existence is only a transport route to the original operation. TypeScript
    # validates scope, fingerprint and frozen admission before replay/recovery.
    # Without that operation, retain current due admission and the original wire.
    if _monitor_poll_receipt_path(runtime_root, goal_id, effect_id).exists():
        return todo_id, effect_id
    return None, None


def _observation_packet(
    *,
    before: PayloadView,
    reason_summary: str | None,
    todo_id: str | None,
    target_key: str | None,
    result_hash: str | None,
    material_change: bool,
    material_change_scope: str | None,
    agent_id: str | None = None,
    settlement_todo_id: str | None = None,
    cadence: str | None = None,
    next_due_at: str | None = None,
    next_agent_todo: str | None = None,
    next_action_kind: str | None = None,
    next_task_repository: str | None = None,
    next_required_capabilities: Sequence[str] | None = None,
    next_continuation_policy: str | None = None,
    next_target_key: str | None = None,
    next_user_todo: str | None = None,
    next_user_task_class: str | None = None,
    next_claimed_by: str | None = None,
    next_agent_priority: str | None = None,
    next_user_priority: str | None = None,
    task_lease_idempotency_key: str | None = None,
    task_lease_expected_version: int | None = None,
) -> Payload:
    proof = (
        {
            "idempotency_key": task_lease_idempotency_key,
            "expected_version": task_lease_expected_version,
        }
        if task_lease_idempotency_key is not None or task_lease_expected_version is not None
        else None
    )
    return {
        **({"lease_proof": proof} if proof is not None else {}),
        "actor_agent_id": normalize_todo_claimed_by(agent_id)
        or quota_decision_agent_id(_mapping(before)),
        "settlement_todo_id": settlement_todo_id,
        "reason_summary": reason_summary,
        "todo_id": todo_id,
        "target_key": target_key,
        "result_hash": result_hash,
        "material_change": material_change,
        **({"material_change_scope": material_change_scope} if material_change_scope is not None else {}),
        "cadence": cadence,
        "next_due_at": next_due_at,
        "next_agent_todo": next_agent_todo,
        "next_action_kind": next_action_kind,
        "next_task_repository": next_task_repository,
        "next_required_capabilities": list(next_required_capabilities or []),
        "next_continuation_policy": next_continuation_policy,
        "next_target_key": next_target_key,
        "next_user_todo": next_user_todo,
        "next_user_task_class": next_user_task_class,
        "next_claimed_by": next_claimed_by,
        **({"next_agent_priority": next_agent_priority} if next_agent_priority is not None else {}),
        **({"next_user_priority": next_user_priority} if next_user_priority is not None else {}),
    }


def _request(
    *,
    phase: str,
    effect_id: str,
    runtime_root: Path | None,
    goal_id: str,
    source: str,
    generated_at: str,
    execute: bool,
    expected_index_digest: str | None,
    turn_instance_id: str | None,
    decision: Payload,
    observation: Payload,
    provider_receipt: PayloadView | None = None,
    status_reload_warning: PayloadView | None = None,
    goal_ref: PayloadView | None = None,
    source_admission: PayloadView | None = None,
) -> Payload:
    return {
        "schema_version": (
            "loopx_quota_monitor_poll_commit_request_v1"
            if observation.get("lease_proof") is not None
            else QUOTA_MONITOR_POLL_COMMIT_REQUEST_SCHEMA
        ),
        "phase": phase,
        "effect_id": effect_id,
        "runtime_root": str(runtime_root) if runtime_root is not None else None,
        "goal_id": goal_id,
        "source": source,
        "generated_at": generated_at,
        "execute": execute,
        "expected_index_digest": expected_index_digest,
        "turn_instance_id": turn_instance_id,
        "decision": decision,
        "observation": observation,
        "provider_receipt": _mapping(provider_receipt) if provider_receipt is not None else None,
        "status_reload_warning": (
            _mapping(status_reload_warning) if status_reload_warning is not None else None
        ),
        **({"goal_ref": _mapping(goal_ref)} if goal_ref is not None else {}),
        **({"source_admission": _mapping(source_admission)} if source_admission is not None else {}),
    }


def _prepend_unique_run(target: Payload, key: str, record: Payload) -> None:
    entries = target.get(key)
    items = entries if isinstance(entries, list) else []
    if record not in items:
        target[key] = [record, *items]


def _status_with_monitor_poll(
    status_payload: PayloadView,
    *,
    goal_id: str,
    index_record: Payload,
) -> Payload:
    after_status = clone_json_mapping(_mapping(status_payload))
    run_history = _mapping(after_status.get("run_history"))
    for goal in _list_items(run_history.get("goals")):
        if isinstance(goal, dict) and str(goal.get("id") or "") == goal_id:
            _prepend_unique_run(goal, "latest_runs", index_record)
            _prepend_unique_run(goal, "runs", index_record)
    _prepend_unique_run(run_history, "recent_runs", index_record)
    after_status["run_history"] = run_history
    return after_status


def _reload_status_after_monitor_writeback(
    status_payload: PayloadView,
    *,
    status_reloader: Callable[[], PayloadView] | None,
) -> tuple[Payload, Payload | None]:
    if status_reloader is None:
        return clone_json_mapping(_mapping(status_payload)), None
    try:
        reloaded = status_reloader()
        if not isinstance(reloaded, dict):
            raise TypeError("status reloader must return a dictionary")
    except Exception as exc:  # noqa: BLE001
        return clone_json_mapping(_mapping(status_payload)), {
            "schema_version": "monitor_poll_status_reload_warning_v0",
            "reason": (
                "monitor todo writeback persisted, but a fresh status "
                "projection could not be collected"
            ),
            "error_type": type(exc).__name__,
            "persisted_writeback": True,
            "after_projection_fresh": False,
            "recommended_action": (
                "rerun quota should-run to select the persisted successor"
            ),
        }
    return _mapping(reloaded), None


def _provider_writeback(
    plan: PayloadView,
    *,
    registry_path: Path,
    runtime_root: Path,
    available_capabilities: list[str] | None = None,
) -> Payload:
    lease_proof = _mapping(plan.get("lease_proof"))
    result = write_monitor_poll_todo_state(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=str(plan.get("goal_id") or ""),
        generated_at=str(plan.get("generated_at") or ""),
        execute=plan.get("execute") is True,
        monitor_effect_id=str(plan.get("monitor_effect_id") or "") or None,
        todo_id=_opt_str(plan.get("todo_id")),
        target_key=_opt_str(plan.get("target_key")),
        result_hash=_opt_str(plan.get("result_hash")),
        material_change=plan.get("material_change") is True,
        material_change_scope=_opt_str(plan.get("material_change_scope")),
        cadence=_opt_str(plan.get("cadence")),
        next_due_at=_opt_str(plan.get("next_due_at")),
        reason_summary=_opt_str(plan.get("reason_summary")),
        next_agent_todo=_opt_str(plan.get("next_agent_todo")),
        next_action_kind=_opt_str(plan.get("next_action_kind")),
        next_task_repository=_opt_str(plan.get("next_task_repository")),
        next_required_capabilities=_str_list(plan.get("next_required_capabilities")),
        next_continuation_policy=_opt_str(plan.get("next_continuation_policy")),
        next_target_key=_opt_str(plan.get("next_target_key")),
        next_user_todo=_opt_str(plan.get("next_user_todo")),
        next_user_task_class=_opt_str(plan.get("next_user_task_class")),
        next_claimed_by=_opt_str(plan.get("next_claimed_by")),
        next_agent_priority=_opt_str(plan.get("next_agent_priority")),
        next_user_priority=_opt_str(plan.get("next_user_priority")),
        agent_id=_opt_str(plan.get("agent_id")),
        task_lease_idempotency_key=_opt_str(lease_proof.get("idempotency_key")),
        task_lease_expected_version=_opt_int(lease_proof.get("expected_version")),
        gate_scope_guard=plan.get("gate_scope_guard") is True,
        available_capabilities=available_capabilities,
        admitted_resume_when=_opt_str(plan.get("admitted_resume_when")),
        legacy_batch_version=_opt_int(plan.get("legacy_batch_version")),
    )
    if not isinstance(result, dict):
        raise TypeError("monitor Todo provider returned no writeback receipt")
    return _mapping(result)


def _proof(value: object) -> tuple[str, int] | None:
    if not isinstance(value, Mapping):
        return None
    key = value.get("idempotency_key")
    version = value.get("expected_version")
    if (
        not isinstance(key, str)
        or not key
        or key != key.strip()
        or not isinstance(version, int)
        or isinstance(version, bool)
        or not 1 <= version <= 9007199254740991
    ):
        return None
    return key, version


def _receipt_proof(
    *, runtime_root: Path, goal_id: str, effect_id: str
) -> tuple[bool, tuple[str, int] | None]:
    transaction = _monitor_poll_receipt_path(runtime_root, goal_id, effect_id)
    try:
        raw = read_regular_file_text(
            transaction,
            max_bytes=_MAX_MONITOR_POLL_RECEIPT_BYTES,
            label="monitor-poll transaction receipt",
            allow_hard_links=False,
            missing_ok=True,
        )
        if raw is None:
            return False, None
        receipt = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise QuotaCommandValidationError(
            "prior monitor-poll transaction receipt cannot be read for lease-proof replay"
        ) from exc
    if not isinstance(receipt, Mapping) or receipt.get("effect_id") != effect_id:
        raise QuotaCommandValidationError(
            "prior monitor-poll transaction receipt has an invalid effect identity"
        )
    status = receipt.get("status")
    if status == "provider_pending":
        source = receipt.get("provider_plan")
        unleased_schema = "monitor_poll_todo_provider_plan_v0"
    elif status in {"prepared", "committed"}:
        record = receipt.get("record")
        event = record.get("monitor_event") if isinstance(record, Mapping) else None
        source = event.get("todo_writeback") if isinstance(event, Mapping) else None
        unleased_schema = "monitor_poll_todo_writeback_v0"
    else:
        source = None
        unleased_schema = ""
    value = source.get("lease_proof") if isinstance(source, Mapping) else None
    if value is None and isinstance(source, Mapping) and source.get("schema_version") == unleased_schema:
        # A committed legacy or soft-claim observation has no lease to replay.
        # Keep it distinct from a missing receipt so the caller can still
        # reject a later hard-lease authority transition.
        return True, None
    proof = _proof(value)
    if proof is None:
        raise QuotaCommandValidationError(
            "prior monitor-poll transaction receipt lacks a valid lease proof; reconcile this effect before retrying"
        )
    return True, proof


def current_monitor_lease_proof(
    *, runtime_root: Path, goal_id: str, todo_id: str, agent_id: str, effect_id: str
) -> tuple[str | None, int | None]:
    """Resolve an existing proof; never claim, renew, or relax a lease."""
    from ..coordination.local_authority import read_canonical_todos_if_promoted
    from ..work_items.task_lease import lease_is_active

    snapshot = read_canonical_todos_if_promoted(
        runtime_root=runtime_root, goal_id=goal_id, include_leases=True,
    )
    has_prior, prior = _receipt_proof(
        runtime_root=runtime_root, goal_id=goal_id, effect_id=effect_id
    )
    if has_prior:
        if prior is None and (
            snapshot.get("handoff_mode") == "hard_lease"
            or any(lease.get("todo_id") == todo_id for lease in snapshot["leases"])
        ):
            raise QuotaCommandValidationError(
                "prior monitor-poll transaction receipt has no lease proof for current canonical authority"
            )
        return prior if prior is not None else (None, None)
    leases = [lease for lease in snapshot["leases"] if lease.get("todo_id") == todo_id]
    if snapshot.get("handoff_mode") != "hard_lease" and not leases:
        return None, None
    active = [lease for lease in leases if lease_is_active(lease)]
    if len(active) != 1 or active[0].get("owner") != agent_id:
        raise QuotaCommandValidationError(
            "monitor-poll requires a current active task lease owned by --agent-id; "
            "acquire or renew that exact Monitor lease before observing"
        )
    lease = active[0]
    proof = _proof({
        "idempotency_key": lease.get("idempotency_key"),
        "expected_version": lease.get("version"),
    })
    if proof is None:
        raise QuotaCommandValidationError("current active task lease has no valid execution proof")
    return proof

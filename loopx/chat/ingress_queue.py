"""Thin Python dispatcher over the TypeScript queued-turn store owner."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack
from datetime import datetime
from pathlib import Path
from typing import cast

from ..control_plane.chat_turn_acceptance import decode_input_mutation_allowed_ids
from .attachments import normalize_chat_attachments, validate_chat_turn_envelope
from .ingress_common import IngressStoreHostProtocol, LockFileFn, as_dict, chat_store_transact, store_cache_dropper


def _flush_session_events(host: IngressStoreHostProtocol, session_id: str) -> None:
    lock = getattr(host, "_event_lock", None)
    pending = getattr(host, "_event_pending", None)
    if lock is None or not isinstance(pending, dict):
        return
    with lock:
        turn_ids = [tid for sid, tid in pending if sid == session_id]
    for tid in turn_ids:
        host.flush_events(session_id, tid)


def queued_turns_with_mutation_allowed(
    host: IngressStoreHostProtocol, session_id: str, *, strict: bool = False,
    include_reserved: bool = False, capacity_at: str | None = None,
    include_recovery: bool = False,
) -> tuple[list[dict[str, object]], set[str]]:
    """List ordered queued Turns and TS-authorized mutable Turn IDs in one call."""
    failed = getattr(host, "_last_read_error_paths", None)
    if isinstance(failed, dict):
        failed.pop(session_id, None)

    def record_error(error_path: Path) -> None:
        err_map = getattr(host, "_last_read_error_paths", None)
        if not isinstance(err_map, dict):
            err_map = {}
            setattr(host, "_last_read_error_paths", err_map)
        err_map[session_id] = error_path

    request_payload: dict[str, object] = {
        "session_id": session_id,
        "strict": strict,
        "include_reserved": include_reserved,
        "capacity_at": capacity_at,
    }
    if include_recovery:
        request_payload["include_recovery"] = True
    payload = chat_store_transact(
        host.root.parent, "queue.list",
        request_payload,
        on_error_path=record_error,
    )
    raw = payload.get("turns")
    if not isinstance(raw, list):
        raise ValueError("chat queue selection result has invalid turns")
    turns: list[dict[str, object]] = []
    turn_ids: set[str] = set()
    for row in raw:
        if not isinstance(row, dict) or not isinstance(tid := row.get("turn_id"), str) or not tid or tid in turn_ids:
            raise ValueError("chat queue selection result has invalid turns")
        turn_ids.add(tid)
        turns.append(row)
    allowed_ids = decode_input_mutation_allowed_ids(payload.get("input_mutation_allowed_ids"), turn_ids)
    return turns, allowed_ids


def queued_turns(
    host: IngressStoreHostProtocol, session_id: str, *, strict: bool = False,
    include_reserved: bool = False, capacity_at: str | None = None,
    include_recovery: bool = False,
) -> list[dict[str, object]]:
    """List ordered queued Turns persisted and selected by the TypeScript store."""
    turns, _ = queued_turns_with_mutation_allowed(
        host, session_id, strict=strict, include_reserved=include_reserved, capacity_at=capacity_at,
        include_recovery=include_recovery,
    )
    return turns


def queue_steering_lock(
    host: IngressStoreHostProtocol, session_id: str, turn_id: str, *, lock_fn: LockFileFn,
) -> AbstractContextManager[object]:
    """Use the same Session->Turn fences as automatic queue consumption."""
    stack = ExitStack()
    try:
        stack.enter_context(host._session_lock(session_id))
        stack.enter_context(lock_fn(host._session_path(session_id), agent_id="loopx-chat", operation="steer_session_queue_turn"))
        stack.enter_context(lock_fn(host._turn_path(session_id, turn_id), agent_id="loopx-chat", operation="steer_queued_chat_turn"))
        return stack
    except BaseException:
        stack.close()
        raise


def mutate_queued_input(
    host: IngressStoreHostProtocol, session_id: str, turn_id: str,
    request: Mapping[str, object], *, lock_fn: LockFileFn,
) -> dict[str, object]:
    """Execute the TypeScript queue-input mutation transaction directly on disk."""
    del lock_fn
    host.flush_events(session_id, turn_id)
    req = cast(dict[str, object], request) if isinstance(request, dict) else as_dict(request)
    return as_dict(chat_store_transact(
        host.root.parent, "queue.mutate", {"session_id": session_id, "turn_id": turn_id, "request": req},
        drop_cache=store_cache_dropper(host),
    ).get("result"))


def reorder_queued_turns(
    host: IngressStoreHostProtocol, session_id: str,
    request: Mapping[str, object], *, lock_fn: LockFileFn,
) -> dict[str, object]:
    """Persist an explicit FIFO order for queued Turns via the TypeScript store."""
    del lock_fn
    req = cast(dict[str, object], request) if isinstance(request, dict) else as_dict(request)
    return as_dict(chat_store_transact(
        host.root.parent, "queue.reorder", {"session_id": session_id, "request": req},
        drop_cache=store_cache_dropper(host),
    ).get("result"))


def write_queue_steering(
    host: IngressStoreHostProtocol, session_id: str, turn: dict[str, object], plan: Mapping[str, object],
) -> dict[str, object]:
    """Persist the typed steering plan inside the caller's cross-runtime fences."""
    tid = str(turn.get("turn_id") or "")
    if tid:
        host.flush_events(session_id, tid)
    held = (host._session_path(session_id), host._turn_path(session_id, tid)) if tid else ()
    plan_dict = cast(dict[str, object], plan) if isinstance(plan, dict) else as_dict(plan)
    return as_dict(chat_store_transact(
        host.root.parent, "queue.write_steering", {"session_id": session_id, "turn": turn, "plan": plan_dict},
        held_lock_paths=held, number_source=turn, drop_cache=store_cache_dropper(host),
    ).get("turn"))


def complete_recovered_terminalization(
    host: IngressStoreHostProtocol, session_id: str, turn_id: str,
    session: Mapping[str, object] | None, turn: Mapping[str, object] | None, *,
    recovery_messages: Mapping[str, str], lock_fn: LockFileFn | None = None,
) -> None:
    """Finish already-persisted failure terminalization in the TypeScript store."""
    del lock_fn
    host.flush_events(session_id, turn_id)
    chat_store_transact(
        host.root.parent, "queue.complete_recovered_terminalization",
        {
            "session_id": session_id, "turn_id": turn_id,
            "session": as_dict(session) if session is not None else None,
            "turn": as_dict(turn) if turn is not None else None,
            "recovery_messages": dict(recovery_messages),
        },
        held_lock_paths=(host._session_path(session_id), host._turn_path(session_id, turn_id)),
        drop_cache=store_cache_dropper(host),
    )


def create_queued_turn(
    host: IngressStoreHostProtocol, session_id: str, *, client_turn_id: str, message: str,
    attachments: Sequence[Mapping[str, object]] | None = None,
    uploads: Sequence[Mapping[str, object]] | None = None,
    goal_instance_id: str | None = None, ttl_seconds: int | None = None,
    origin: str = "external", external_agent_target: Mapping[str, object] | None = None,
    collaboration_request: Mapping[str, object] | None = None,
    managed_instruction: Mapping[str, object] | None = None,
    session_snapshot: Mapping[str, object] | None = None,
    validate_session: Callable[[Mapping[str, object]], None] | None = None,
    max_pending: int, lock_fn: LockFileFn,
) -> tuple[dict[str, object], bool]:
    """Persist one follow-up queued Turn via the TypeScript store transaction."""
    del lock_fn
    from ..control_plane.runtime.effect_client_errors import EffectRuntimeResponseAmbiguous
    from .steward_uploads import normalize_turn_uploads

    norm_uploads = normalize_turn_uploads(uploads, session_id)
    norm_attachments = cast(list[dict[str, object]], normalize_chat_attachments(attachments))
    if norm_attachments:
        validate_chat_turn_envelope({"message": message, "attachments": norm_attachments})
    ext_target = as_dict(external_agent_target) if external_agent_target is not None else None
    collab_req = as_dict(collaboration_request) if collaboration_request is not None else None
    managed_inst = as_dict(managed_instruction) if managed_instruction is not None else None
    _flush_session_events(host, session_id)
    validated_session: dict[str, object] | None = None
    require_validated = validate_session is not None
    # A new owner input has already read its binding. Reuse that witness to
    # avoid a full inventory walk just to request validation. Core compares
    # every field under lock and challenges again on any intervening change.
    if session_snapshot is not None and validate_session is not None:
        validate_session(session_snapshot)
        validated_session = dict(session_snapshot)
    params: dict[str, object] = {
        "session_id": session_id, "client_turn_id": client_turn_id, "message": str(message),
        "attachments": norm_attachments, "uploads": norm_uploads, "goal_instance_id": goal_instance_id,
        "ttl_seconds": ttl_seconds, "origin": origin, "external_agent_target": ext_target,
        "collaboration_request": collab_req, "managed_instruction": managed_inst, "max_pending": max_pending,
        "require_validated_session": require_validated,
    }
    for _ in range(4):
        num_src = {
            "attachments": norm_attachments, "uploads": norm_uploads,
            "external_agent_target": ext_target, "collaboration_request": collab_req,
            "managed_instruction": managed_inst, "validated_session": validated_session,
        }
        try:
            resp = chat_store_transact(
                host.root.parent, "queue.create", {**params, "validated_session": validated_session},
                number_source=num_src, drop_cache=store_cache_dropper(host),
            )
        except EffectRuntimeResponseAmbiguous:
            if managed_inst is None or not require_validated or validated_session is None:
                raise
            # With validation required but no witness, Core can only verify
            # an exact replay or return a challenge. Never answer that challenge
            # on this path: an unknown outcome is not permission to write again.
            resp = chat_store_transact(
                host.root.parent, "queue.create", {**params, "validated_session": None},
                number_source={**num_src, "validated_session": None}, drop_cache=store_cache_dropper(host),
            )
            if resp.get("created") is not False or not resp.get("turn"):
                raise
        if resp.get("retry_validate_session") is True and validate_session is not None:
            refreshed = as_dict(resp.get("session"))
            validate_session(refreshed)
            validated_session = refreshed
            continue
        return as_dict(resp.get("turn")), bool(resp.get("created"))
    raise RuntimeError("chat session changed repeatedly during queued turn admission")


def recover_queued_turn_input(
    host: IngressStoreHostProtocol,
    session_id: str,
    turn: Mapping[str, object],
    *,
    append_message: bool = True,
) -> None:
    """Finish interrupted input IO via the TypeScript store owner."""
    if tid := str(turn.get("turn_id") or ""):
        host.flush_events(session_id, tid)
    chat_store_transact(
        host.root.parent, "queue.recover_input",
        {"session_id": session_id, "turn": as_dict(turn), "append_message": append_message},
        number_source=turn, drop_cache=store_cache_dropper(host),
    )


def settle_expired_queued_turns(
    host: IngressStoreHostProtocol, session_id: str, *, now: datetime,
    recover_mutations: bool = False, held_lock_paths: tuple[Path, ...] = (),
) -> list[dict[str, object]]:
    """Persist queue expiry in TypeScript and return the live queued Turns."""
    _flush_session_events(host, session_id)
    payload: dict[str, object] = {
        "session_id": session_id,
        "now": now.isoformat().replace("+00:00", "Z"),
    }
    if recover_mutations:
        payload["recover_mutations"] = True
    raw = chat_store_transact(
        host.root.parent, "queue.settle_expired",
        payload,
        held_lock_paths=held_lock_paths,
        drop_cache=store_cache_dropper(host),
    ).get("turns")
    return cast(list[dict[str, object]], raw) if isinstance(raw, list) else []


def fail_unrecoverable_queued_turn(
    host: IngressStoreHostProtocol, session_id: str, turn_id: str, *,
    error_code: str, error: str, lock_fn: LockFileFn,
) -> dict[str, object] | None:
    """Quarantine one unrecoverable queued Turn in the TypeScript store."""
    del lock_fn
    host.flush_events(session_id, turn_id)
    raw = chat_store_transact(
        host.root.parent, "queue.fail_unrecoverable",
        {"session_id": session_id, "turn_id": turn_id, "error_code": error_code, "error": error},
        drop_cache=store_cache_dropper(host),
    ).get("turn")
    return as_dict(raw) if isinstance(raw, Mapping) else None

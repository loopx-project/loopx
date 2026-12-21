"""Queued Chat turn discovery, admission, mutation, steering, and recovery helpers."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, nullcontext
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from typing import cast
import uuid

from ..control_plane.runtime.time import chronology_key
from .attachments import normalize_chat_attachments, validate_chat_turn_envelope
from .ingress_common import (
    IngressStoreHostProtocol,
    LockFileFn,
    QUEUED_TURN_ATTACHMENTS_INVALID_CODE,
    QueuedTurnAttachmentRecoveryError,
    as_dict,
    as_mapping,
    read_chat_json,
    validate_recoverable_attachments,
)
from .ingress_discovery import admission_turn_rows, read_strict_turn_state

def queued_turns(
    host: IngressStoreHostProtocol,
    session_id: str,
    *,
    strict: bool = False,
    include_reserved: bool = False,
    capacity_at: str | None = None,
) -> list[dict[str, object]]:
    """List ordered queued Turns projected through the TS queue selection owner."""
    from ..control_plane.collaboration.source_chat_observation import CHAT_TURN_SCHEMA_VERSION

    session = host.load_session(session_id)
    if session is None:
        raise KeyError("chat session was not found")
    active_turn_id = str(session.get("active_turn_id") or "")
    turns_dir = host._session_dir(session_id) / "turns"
    rows: list[dict[str, object]] = []

    def read(path: Path) -> dict[str, object]:
        if strict:
            return read_strict_turn_state(path, session_id=session_id)
        return read_chat_json(path)

    for _, payload, _ in host._turn_discovery_rows(session_id, turns_dir, read):
        if (
            payload.get("schema_version") == CHAT_TURN_SCHEMA_VERSION
            and payload.get("status") == "queued"
            and str(payload.get("turn_id") or "") != active_turn_id
        ):
            rows.append(payload)
    # The ordinary read has no selectable Turn when storage has no queued
    # candidates. Explicit capacity and strict reads still use the owner.
    if not rows and not strict and not include_reserved and capacity_at is None:
        return []

    from ..control_plane.chat_turn_acceptance import queued_chat_turn_ids

    selected = set(
        queued_chat_turn_ids(
            rows,
            active_turn_id,
            include_reserved=include_reserved,
            capacity_at=capacity_at,
        )
    )
    return sorted(
        [row for row in rows if row["turn_id"] in selected],
        key=lambda item: (
            chronology_key(item.get("created_at")),
            str(item.get("turn_id") or ""),
        ),
    )


def queue_steering_lock(
    host: IngressStoreHostProtocol,
    session_id: str,
    turn_id: str,
    *,
    lock_fn: LockFileFn,
) -> AbstractContextManager[object]:
    """Use the same Session->Turn fences as automatic queue consumption."""
    stack = ExitStack()
    try:
        stack.enter_context(host._session_lock(session_id))
        stack.enter_context(
            lock_fn(
                host._session_path(session_id),
                agent_id="loopx-chat",
                operation="steer_session_queue_turn",
            )
        )
        stack.enter_context(
            lock_fn(
                host._turn_path(session_id, turn_id),
                agent_id="loopx-chat",
                operation="steer_queued_chat_turn",
            )
        )
        return stack
    except BaseException:
        stack.close()
        raise


def _apply_queued_input_message_patch(
    messages_path: Path,
    *,
    turn_id: str,
    turn: Mapping[str, object],
    receipt: Mapping[str, object],
    message_patch: Mapping[str, object],
    lock_fn: LockFileFn,
    allow_missing_transcript: bool = False,
) -> None:
    from .store import _read_jsonl
    from ..file_lock import write_bytes_atomic

    with lock_fn(messages_path, agent_id="loopx-chat", operation="update_queued_input"):
        rows = cast(
            list[dict[str, object]],
            _read_jsonl(messages_path, raise_on_error=True, strict=True),
        )
        matches = [r for r in rows if r.get("turn_id") == turn_id and r.get("role") == "user"]
        if not matches and allow_missing_transcript:
            return
        if len(matches) != 1:
            raise OSError("Original queued input is unavailable")
        row = matches[0]
        if row.get("queue_input_revision", 0) != receipt["input_revision"]:
            if row.get("text") != turn["message"] or row.get("attachments") != turn.get("attachments"):
                raise OSError("Original queued input changed")
            if "text" in message_patch:
                history = row.get("queue_edit_history")
                prior_history = list(history) if isinstance(history, list) else []
                row["queue_edit_history"] = [
                    *prior_history,
                    {
                        "text": row["text"],
                        "input_revision": turn.get("input_revision", 0),
                        "operation_id": receipt["operation_id"],
                    },
                ]
            row.update(message_patch)
            write_bytes_atomic(
                messages_path,
                ("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)).encode(),
                preserve_mode=True,
            )
        elif any(row.get(key) != value for key, value in message_patch.items()):
            raise OSError("Queued input revision conflicts with its receipt")


def mutate_queued_input(
    host: IngressStoreHostProtocol,
    session_id: str,
    turn_id: str,
    request: Mapping[str, object],
    *,
    lock_fn: LockFileFn,
) -> dict[str, object]:
    """Execute the TS owner's recoverable input plan under the consumer fences."""
    from .store import _atomic_write_json, utc_now
    from ..control_plane.chat_turn_acceptance import plan_queued_chat_mutation

    with host.queue_steering_lock(session_id, turn_id):
        session, turn = host.load_session(session_id), host.load_turn(session_id, turn_id)
        if session is None or turn is None:
            raise KeyError("chat turn was not found")
        request_dict = (
            cast(dict[str, object], request) if isinstance(request, dict) else as_dict(request)
        )
        plan = as_mapping(plan_queued_chat_mutation(session, turn, request_dict))
        if plan["action"] == "reject":
            raise RuntimeError(str(plan["error_code"]))
        receipt = as_dict(plan["receipt"])
        if plan["action"] == "apply":
            allow_missing_transcript = False
            if turn.get("_queue_mutation") is None:
                try:
                    host._recover_queued_turn_input(session_id, turn)
                except QueuedTurnAttachmentRecoveryError:
                    if receipt.get("action") != "cancel":
                        raise
                    allow_missing_transcript = True
            elif receipt.get("action") == "cancel":
                try:
                    validate_recoverable_attachments(turn.get("attachments"))
                except QueuedTurnAttachmentRecoveryError:
                    allow_missing_transcript = True
            path = host._turn_path(session_id, turn_id)
            # The receipt precedes all other writes. A partial write stays
            # reserved, including across process death; only this identity
            # can finish it. No native call or active-Turn interrupt occurs.
            turn = {
                **turn,
                "_queue_mutation": receipt,
                "_queue_original_message": turn.get("_queue_original_message", turn["message"]),
            }
            _atomic_write_json(path, turn, preserve_mode=True)
            messages_path = host._session_dir(session_id) / "messages.jsonl"
            _apply_queued_input_message_patch(
                messages_path,
                turn_id=turn_id,
                turn=turn,
                receipt=receipt,
                message_patch=as_mapping(plan["message_patch"]),
                lock_fn=lock_fn,
                allow_missing_transcript=allow_missing_transcript,
            )
            event = as_mapping(plan["event"])
            event_kind = str(event["kind"])
            event_payload = as_dict(event["payload"])
            if not any(
                e.get("kind") == event_kind and e.get("payload") == event_payload
                for e in host.events_after(session_id, turn_id, None)
            ):
                host.append_event(session_id, turn_id, kind=event_kind, payload=event_payload)
            # Metadata edits do not invent worker activity; invalidate the
            # existing Session history cache without changing liveness.
            session["updated_at"] = utc_now()
            _atomic_write_json(host._session_path(session_id), session, preserve_mode=True)
            turn.update(as_mapping(plan["turn_patch"]))
            existing_ops = turn.get("_queue_operations")
            prior_ops = list(existing_ops) if isinstance(existing_ops, list) else []
            turn["_queue_operations"] = [*prior_ops, receipt]
            turn.pop("_queue_mutation")
            if receipt["action"] == "cancel":
                turn["completed_at"] = utc_now()
            _atomic_write_json(path, turn, preserve_mode=True)
        return {
            "session_id": session_id,
            "queued_turn_id": turn_id,
            "operation_id": receipt["operation_id"],
            "action": receipt["action"],
            "input_revision": receipt["input_revision"],
            "status": "applied",
        }


def write_queue_steering(
    host: IngressStoreHostProtocol,
    session_id: str,
    turn: dict[str, object],
    plan: Mapping[str, object],
) -> dict[str, object]:
    """Persist the typed plan while the caller holds both queue fences."""
    from .store import _atomic_write_json, utc_now

    if plan["action"] not in {"dispatch", "complete", "release"}:
        return turn
    reservation = as_dict(plan["reservation"])
    updated_turn: dict[str, object] = {**turn, "_queue_steering": reservation}
    if plan["action"] == "complete":
        # Keep the existing SSE response envelope for older readers. The
        # adoption marker distinguishes this receipt from a model answer;
        # no assistant transcript row or invented answer is published.
        response: dict[str, object] = {
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "",
            "proposals": [],
            "protected_action": None,
            "gate": None,
        }
        updated_turn.update(
            status="completed",
            completed_at=updated_turn.get("completed_at") or utc_now(),
            response=response,
        )
    turn_id = str(updated_turn["turn_id"])
    _atomic_write_json(host._turn_path(session_id, turn_id), updated_turn, preserve_mode=True)
    if plan["action"] == "complete":
        payload: dict[str, object] = {
            "steered_into_turn_id": reservation["target_turn_id"],
            "response": updated_turn["response"],
        }
        if not any(
            e.get("kind") == "turn.completed" and e.get("payload") == payload
            for e in host.events_after(session_id, turn_id, None)
        ):
            host.append_event(session_id, turn_id, kind="turn.completed", payload=payload)
    return updated_turn


def _has_turn_failed_event(
    host: IngressStoreHostProtocol, session_id: str, turn_id: str, *, error_code: str, message: str
) -> bool:
    return any(
        event.get("kind") == "turn.failed"
        and as_mapping(event.get("payload")).get("error_code") == error_code
        and as_mapping(event.get("payload")).get("message") == message
        for event in host.events_after(session_id, turn_id, None)
    )


def _ensure_turn_failed_event(
    host: IngressStoreHostProtocol, session_id: str, turn_id: str, *, error_code: str, message: str
) -> None:
    if not _has_turn_failed_event(host, session_id, turn_id, error_code=error_code, message=message):
        payload: dict[str, object] = {"error_code": error_code, "message": message}
        host.append_event(session_id, turn_id, kind="turn.failed", payload=payload)


def complete_recovered_terminalization(
    host: IngressStoreHostProtocol, session_id: str, turn_id: str,
    session: Mapping[str, object] | None, turn: Mapping[str, object] | None, *,
    recovery_messages: Mapping[str, str], lock_fn: LockFileFn | None = None,
) -> None:
    """Finish the lifecycle owner's already-persisted failure, never dispatch.

    State precedes the event, error message and claim release. If one of
    those writes failed, retain the exact recovery result and idempotently
    finish only its missing writes under the caller's execution fence (or
    under the Turn write lock for pre-execution queued-attachment quarantine).
    """
    from .store import CHAT_SESSION_MODE_MANAGED, utc_now

    if session is None or turn is None or turn.get("status") != "failed":
        return
    code = str(turn.get("error_code") or "")
    message = recovery_messages.get(code)
    if message is None:
        return  # Match this owner's recorded recovery, not arbitrary failures.
    if code == QUEUED_TURN_ATTACHMENTS_INVALID_CODE:
        if turn.get("error") != message or _has_turn_failed_event(
            host, session_id, turn_id, error_code=code, message=message
        ):
            return
        fence: AbstractContextManager[object] = (
            lock_fn(host._turn_path(session_id, turn_id), agent_id="loopx-chat",
                    operation="complete_recovered_queued_turn_failure")
            if lock_fn is not None else nullcontext()
        )
        with fence:
            current = host.load_turn(session_id, turn_id)
            if current is None or (current.get("status"), current.get("error_code"), current.get("error")) != (
                "failed", code, message
            ):
                return
            _ensure_turn_failed_event(host, session_id, turn_id, error_code=code, message=message)
        return
    if session.get("session_mode") != CHAT_SESSION_MODE_MANAGED:
        return
    if code != "server_restarted" and turn.get("error") != message:
        return  # Match this owner's recorded recovery, not arbitrary failures.
    _ensure_turn_failed_event(host, session_id, turn_id, error_code=code, message=message)
    if not any(
        item.get("turn_id") == turn_id and item.get("role") == "error" and item.get("text") == message
        for item in host.messages(session_id)
    ):
        host.append_message(session_id, role="error", text=message, turn_id=turn_id)
    if session.get("active_turn_id") == turn_id:
        host.release_active_turn(
            session_id, turn_id, last_activity_at=str(turn.get("completed_at") or utc_now()), last_error_code=code
        )


def _build_queued_turn_payload(
    *,
    schema_version: str,
    turn_id: str,
    session_id: str,
    client_id: str,
    message: str,
    normalized_attachments: list[dict[str, object]],
    normalized_uploads: list[dict[str, object]] | None,
    origin_id: str,
    now: datetime,
    now_text: str,
    ttl_seconds: int | None,
    goal_instance_token: str | None,
    external_agent_target: Mapping[str, object] | None,
    collaboration_request: Mapping[str, object] | None,
) -> dict[str, object]:
    expires_at = (
        (now + timedelta(seconds=max(1, ttl_seconds))).isoformat().replace("+00:00", "Z")
        if ttl_seconds is not None
        else None
    )
    return {
        "schema_version": schema_version,
        "turn_id": turn_id,
        "session_id": session_id,
        **({"goal_instance_id": goal_instance_token} if goal_instance_token is not None else {}),
        "client_turn_id": client_id,
        "status": "queued",
        **({"external_agent_target": external_agent_target} if external_agent_target is not None else {}),
        **({"collaboration_request": collaboration_request} if collaboration_request is not None else {}),
        "message": str(message),
        **({"attachments": normalized_attachments} if normalized_attachments else {}),
        **({"uploads": normalized_uploads} if normalized_uploads else {}),
        "origin": origin_id,
        "upstream_turn_id": None,
        "response": None,
        "error_code": None,
        "error": None,
        "created_at": now_text,
        "expires_at": expires_at,
        "started_at": None,
        "first_event_at": None,
        "completed_at": None,
        "last_activity_at": now_text,
        "delta_count": 0,
        "sse_reconnect_count": 0,
    }


def create_queued_turn(
    host: IngressStoreHostProtocol,
    session_id: str,
    *,
    client_turn_id: str,
    message: str,
    attachments: Sequence[Mapping[str, object]] | None = None,
    uploads: Sequence[Mapping[str, object]] | None = None,
    goal_instance_id: str | None = None,
    ttl_seconds: int | None = None,
    origin: str = "external",
    external_agent_target: Mapping[str, object] | None = None,
    collaboration_request: Mapping[str, object] | None = None,
    managed_instruction: Mapping[str, object] | None = None,
    validate_session: Callable[[Mapping[str, object]], None] | None = None,
    max_pending: int,
    lock_fn: LockFileFn,
) -> tuple[dict[str, object], bool]:
    """Persist one follow-up without replacing the active Turn.

    Accepted user input has no implicit wall-clock expiry. Callers may
    still supply an explicit TTL for time-sensitive work. Queue capacity,
    source revalidation and Stop remain independent bounds.
    """
    from ..chat import require_matching_replay
    from .store import CHAT_TURN_SCHEMA_VERSION, _atomic_write_json, utc_now
    from ..control_plane.chat_turn_acceptance import queued_chat_turn_ids
    from ..control_plane.collaboration.source_chat_observation import (
        _opaque_id,
    )

    client_id = _opaque_id(client_turn_id, field="client_turn_id")
    from .steward_uploads import normalize_turn_uploads
    normalized_uploads = normalize_turn_uploads(uploads, session_id)
    normalized_attachments = cast(list[dict[str, object]], normalize_chat_attachments(attachments))
    attachments_payload = normalized_attachments or None
    if attachments_payload:
        validate_chat_turn_envelope({"message": message, "attachments": attachments_payload})
    session_path = host._session_path(session_id)
    with host.runtime_activation_lock(), host._session_lock(session_id):
        with lock_fn(
            session_path,
            agent_id="loopx-chat",
            operation="create_chat_queued_turn",
        ):
            existing = host._read_verified_client_hint(session_id, client_id)
            queued_candidates: list[dict[str, object]] = []
            if existing is None:
                turns_dir = host._session_dir(session_id) / "turns"
                if turns_dir.is_dir():
                    for path, observation, fresh_row in admission_turn_rows(host, session_id, turns_dir):
                        if observation.get("client_turn_id") == client_id:
                            existing = host._matched_discovered_turn(
                                session_id,
                                client_id,
                                path,
                                fresh_row,
                            )
                            host._remember_client_turn_hint(session_id, client_id, path)
                            break
                        if observation.get("status") == "queued":
                            queued_candidates.append(observation)
            if existing is not None:
                if (managed_instruction is not None or (existing.get("loopx_request") or {}).get("work_kind") == "owner_instruction"):
                    if existing.get("loopx_request") != managed_instruction:
                        raise ValueError("managed instruction identity changed")
                require_matching_replay(
                    {**existing, "message": existing.get("_queue_original_message", existing.get("message"))},
                    identity="client_turn_id",
                    request={
                        "message": str(message),
                        "attachments": attachments_payload,
                        "uploads": normalized_uploads,
                        "origin": _opaque_id(origin, field="origin"),
                        "external_agent_target": external_agent_target,
                        **(
                            {"collaboration_request": collaboration_request}
                            if collaboration_request is not None
                            else {}
                        ),
                    },
                )
                # Managed acceptance retains its own message identity and
                # visible text. A queue-mode retry only replays that receipt;
                # the original typed acceptance owner finishes its writes.
                if "_acceptance" not in existing:
                    host._recover_queued_turn_input(session_id, existing)
                return existing, False
            session = host.load_session(session_id)
            if session is None or session.get("status") == "closed":
                raise KeyError("chat session was not found")
            if validate_session is not None:
                validate_session(session)
            now = datetime.now(timezone.utc)
            active_turn_id = str(session.get("active_turn_id") or "")
            filtered_candidates = [
                row
                for row in queued_candidates
                if str(row.get("turn_id") or "") != active_turn_id
            ]
            if filtered_candidates:
                selected = set(
                    queued_chat_turn_ids(
                        filtered_candidates,
                        active_turn_id,
                        include_reserved=True,
                        capacity_at=now.isoformat(),
                    )
                )
                queued_count = sum(
                    1 for row in filtered_candidates if row["turn_id"] in selected
                )
            else:
                queued_count = 0
            if queued_count >= max_pending:
                raise RuntimeError("session_queue_full")
            turn_id = uuid.uuid4().hex
            now_text = now.isoformat().replace("+00:00", "Z")
            origin_id = _opaque_id(origin, field="origin")
            goal_instance_token = (
                _opaque_id(goal_instance_id, field="goal_instance_id")
                if goal_instance_id is not None
                else None
            )
            payload = _build_queued_turn_payload(
                schema_version=CHAT_TURN_SCHEMA_VERSION,
                turn_id=turn_id,
                session_id=session_id,
                client_id=client_id,
                message=message,
                normalized_attachments=normalized_attachments,
                normalized_uploads=normalized_uploads,
                origin_id=origin_id,
                now=now,
                now_text=now_text,
                ttl_seconds=ttl_seconds,
                goal_instance_token=goal_instance_token,
                external_agent_target=external_agent_target,
                collaboration_request=collaboration_request,
            )
            if managed_instruction is not None:
                # Keep the Web source for editing and steering. Bind the execution
                # route to the same durable FIFO item before publishing it.
                payload.update(loopx_execution=True, loopx_request=managed_instruction)
            path = host._turn_path(session_id, turn_id)
            _atomic_write_json(path, payload)
            os.chmod(path, 0o600)
            host._remember_client_turn_hint(session_id, client_id, path)
            session.update(
                {
                    "last_activity_at": now_text,
                    "updated_at": utc_now(),
                }
            )
            _atomic_write_json(session_path, session, preserve_mode=True)
            # Keep the cross-process Session fence through publication:
            # neither another retry nor a queue claim may overtake it.
            host.append_message(
                session_id,
                role="user",
                text=message,
                turn_id=turn_id,
                origin=origin,
                attachments=attachments_payload,
                uploads=normalized_uploads,
            )
            host.append_event(
                session_id,
                turn_id,
                kind="turn.queued",
                payload={"delivery_mode": "session_queue"},
            )
            return payload, True


def recover_queued_turn_input(
    host: IngressStoreHostProtocol,
    session_id: str,
    turn: Mapping[str, object],
) -> None:
    """Finish interrupted input IO under the caller's Session fence.

    The existing queued event follows the transcript append. It is the
    publication marker, so healthy claims need no full transcript scan.
    Recovery uses the saved request, never a retry's replacement text.
    """
    from ..chat import require_matching_message_replay
    from .store import _read_jsonl

    if "_acceptance" in turn:
        raise ValueError("managed Turn acceptance must finish before queue dispatch")
    turn_id = str(turn["turn_id"])
    event_path = host._event_path(session_id, turn_id)
    try:
        with event_path.open("rb") as stream:
            first = stream.readline()
    except FileNotFoundError:
        first = b""
    if first.strip():
        event: object = json.loads(first)
        if isinstance(event, dict) and event.get("kind") == "turn.queued":
            return
    host.flush_events(session_id, turn_id)
    events = _read_jsonl(event_path, raise_on_error=True, strict=True)
    if any(row["kind"] == "turn.queued" for row in events):
        return
    inputs = [
        row
        for row in _read_jsonl(host._session_dir(session_id) / "messages.jsonl", raise_on_error=True, strict=True)
        if row.get("turn_id") == turn_id and row.get("role") == "user"
    ]
    expected_attachments = turn.get("attachments")
    expected: dict[str, object] = {
        "message_id": "queue." + turn_id,
        "role": "user",
        "turn_id": turn_id,
        "text": str(turn["message"]),
        "origin": str(turn["origin"]),
        "attachments": expected_attachments,
        **({"uploads": turn.get("uploads")} if "uploads" in turn else {}),
    }
    if inputs:
        if len(inputs) != 1:
            raise ValueError("queued Turn has ambiguous input messages")
        require_matching_message_replay(inputs[0], expected)
    else:
        attachments = validate_recoverable_attachments(expected_attachments)
        stored_uploads = turn.get("uploads")
        host.append_message(
            session_id,
            message_id="queue." + turn_id,
            role="user",
            turn_id=turn_id,
            text=str(turn["message"]),
            origin=str(turn["origin"]),
            attachments=attachments,
            **({"uploads": stored_uploads} if isinstance(stored_uploads, list) and stored_uploads else {}),
        )
    host.append_event(session_id, turn_id, kind="turn.queued", payload={"delivery_mode": "session_queue"})


def settle_expired_queued_turns(
    host: IngressStoreHostProtocol,
    session_id: str,
    *,
    now: datetime,
) -> list[dict[str, object]]:
    """Persist queue expiry and return the queued Turns still eligible to run."""
    from .store import _atomic_write_json, _instant, utc_now

    live_turns: list[dict[str, object]] = []
    for turn in host.queued_turns(session_id):
        turn_id = str(turn["turn_id"])
        with host._locked_turn_path(session_id, turn_id, "expire_queued_chat_turn") as path:
            # Queue enumeration is only a candidate; a stop or claim may
            # already own the Turn by the time its write lock is acquired.
            current = host.load_turn(session_id, turn_id)
            if current is None or current.get("status") != "queued":
                continue
            expires_at = _instant(current.get("expires_at"))
            if expires_at is None or expires_at > now:
                live_turns.append(current)
                continue
            completed = utc_now()
            current.update({
                "status": "timed_out",
                "error_code": "session_queue_expired",
                "error": "Queued Agent ingress expired before dispatch.",
                "completed_at": completed,
                "last_activity_at": completed,
            })
            _atomic_write_json(path, current, preserve_mode=True)
            host.append_event(
                session_id, turn_id, kind="turn.failed",
                payload={"error_code": "session_queue_expired"},
            )
    return live_turns


def fail_unrecoverable_queued_turn(
    host: IngressStoreHostProtocol,
    session_id: str,
    turn_id: str,
    *,
    error_code: str,
    error: str,
    lock_fn: LockFileFn,
) -> dict[str, object] | None:
    """Quarantine one unrecoverable queued Turn while preserving its raw payload."""
    from .store import _atomic_write_json, utc_now

    path = host._turn_path(session_id, turn_id)
    with lock_fn(path, agent_id="loopx-chat", operation="fail_unrecoverable_queued_chat_turn"):
        current = host.load_turn(session_id, turn_id)
        if current is None or current.get("status") != "queued":
            return None
        completed = utc_now()
        current.update({
            "status": "failed",
            "error_code": error_code,
            "error": error,
            "completed_at": completed,
            "last_activity_at": completed,
        })
        _atomic_write_json(path, current, preserve_mode=True)
        _ensure_turn_failed_event(host, session_id, turn_id, error_code=error_code, message=error)
        return current

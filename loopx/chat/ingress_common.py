"""Shared Zero-Any schema, validation, and protocol contracts for Chat ingress."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence, Set as AbstractSet
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Protocol, TypeAlias, TypeGuard, cast

from ..capabilities.native_chat.file_discovery import FileChatDiscovery
from .attachments import (
    normalize_local_chat_attachments,
    validate_chat_turn_envelope,
)
from .steward_uploads import local_owner_steward, normalize_upload_ids

if TYPE_CHECKING:
    from .runtime import ChatRuntimeController

LockFileFn: TypeAlias = Callable[..., AbstractContextManager[Path]]

NONTERMINAL_TURN_STATES: frozenset[str] = frozenset(
    {"queued", "starting", "running", "completing", "interrupting"}
)

LIVE_STEERING_MANAGED_ADAPTER_KINDS: frozenset[str] = frozenset(
    {"codex_app_server", "oar_runtime", "antigravity_ls"}
)


def attached_live_steering_unavailable(session: Mapping[str, object]) -> bool:
    """Attached hosts must explicitly advertise active-Turn delivery."""
    capabilities = session.get("attached_capabilities")
    return session.get("session_mode") == "attached_host" and (
        not isinstance(capabilities, Mapping) or capabilities.get("live_steering") is not True
    )


def session_live_steering_supported(
    session: Mapping[str, object] | None,
    *,
    live_adapter: object | None = None,
    controller: object | None = None,
) -> bool:
    """Return True only when the Session's mode and adapter support mid-turn live steering."""
    if not isinstance(session, Mapping) or session.get("status") == "closed":
        return False
    if session.get("session_mode") == "attached_host":
        return not attached_live_steering_unavailable(session)
    if live_adapter is None and controller is not None:
        adapter_map = getattr(controller, "adapters", None)
        sid = str(session.get("session_id") or "")
        if isinstance(adapter_map, Mapping) and sid:
            live_adapter = adapter_map.get(sid)
    caps_fn = getattr(live_adapter, "capabilities", None)
    if callable(caps_fn):
        caps = caps_fn()
        if isinstance(caps, Mapping) and "steering" in caps:
            return caps.get("steering") is True
    adapter_kind = str(session.get("adapter_kind") or "").strip()
    if adapter_kind:
        return adapter_kind in LIVE_STEERING_MANAGED_ADAPTER_KINDS
    agent_id = str(session.get("agent_id") or "").strip()
    if agent_id:
        return agent_id in {"codex", "oar", "antigravity"}
    return True


QUEUED_TURN_ATTACHMENTS_INVALID_CODE = "queued_turn_attachments_invalid"
QUEUED_TURN_ATTACHMENTS_INVALID_ERROR = (
    "queued Turn attachments must be null or a list of objects"
)


class QueuedTurnAttachmentRecoveryError(ValueError):
    """Raised when an unrecovered queued Turn carries non-list/non-object attachments."""


class ChatTurnAcceptanceReadError(ValueError):
    """An existing Turn could not be verified for admission or replay."""


class ChatTurnPreconditionFailed(ValueError):
    """A different revision won admission before this message was sent."""


def steering_turn_input(body: dict[str, object], *, local: bool) -> tuple[str, str, list[object]]:
    """Live steering accepts a bounded message or local images, never file uploads."""
    if set(body) - {"message", "client_ingress_id", "attachments"}:
        raise ValueError("unknown steering field")
    validate_chat_turn_envelope(body)
    attachments = body.get("attachments", [])
    if not isinstance(attachments, list) or (attachments and not local):
        raise ValueError("steering images require a local image list")
    message = body.get("message")
    ingress_id = body.get("client_ingress_id")
    if not isinstance(message, str) or not (message.strip() or attachments) or len(message) > 12000:
        raise ValueError("a message of 1–12000 characters or an image is required")
    if not isinstance(ingress_id, str) or not ingress_id.strip():
        raise ValueError("client_ingress_id is required")
    return message, ingress_id, attachments


def local_turn_input(
    session: dict[str, object], body: dict[str, object], *, local_controller: ChatRuntimeController | None,
) -> tuple[str, str | None, list[dict[str, object]]]:
    """Validate the complete local submission before admission or durable queueing."""
    validate_chat_turn_envelope(body)
    if set(body) - {"message", "client_turn_id", "attachments", "uploads", "delivery", "if_session_updated_at", "resume_queued_turn_id"}:
        raise ValueError("unknown turn field")
    local_steward = local_owner_steward(session)
    if "uploads" in body and not local_steward:
        raise ValueError("file uploads require a local-owner Steward conversation")
    upload_ids = normalize_upload_ids(body.get("uploads")) if local_steward else []
    if body.get("delivery") not in (None, "queue"):
        raise ValueError("delivery must be queue when supplied")
    version = body.get("if_session_updated_at")
    if "if_session_updated_at" in body and (
        not isinstance(version, str) or not version.strip() or body.get("delivery") is not None
        or session.get("session_mode") != "managed_runtime" or not session.get("managed_agent_id")
        or session.get("steward_context") is not None or session.get("project_context") is not None
    ):
        raise ValueError("a turn precondition requires a direct managed member message")
    if "resume_queued_turn_id" in body:
        turn_id, client_id = body["resume_queued_turn_id"], body.get("client_turn_id")
        if (not version or not isinstance(turn_id, str) or len(turn_id) != 32
                or any(c not in "0123456789abcdef" for c in turn_id)
                or not isinstance(client_id, str) or not 0 < len(client_id) <= 160
                or client_id != "".join(client_id.split()) or not isinstance(body.get("message"), str)
                or "attachments" in body or "uploads" in body or "delivery" in body):
            raise ValueError("Queued recovery requires the original text, both Turn IDs and the session version.")
    message = str(body.get("message") or "").strip()
    attachments = normalize_local_chat_attachments(session, body.get("attachments"), local_controller=local_controller)
    # Local Steward attachments have already passed the image-only validator.
    if not message and not (local_steward and attachments) and not upload_ids:
        raise ValueError("message is required unless images or uploaded files are attached")
    return message, version if isinstance(version, str) else None, attachments


def queued_resume_facts(
    turn_id: str, client_id: str, expected_updated_at: str | None,
    session: Mapping[str, object] | None, matching: Mapping[str, object] | None,
    turns: Sequence[Mapping[str, object]], messages: Sequence[Mapping[str, object]],
    events: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    """Project locked ingress facts without sending native identifiers or message text."""
    if not session or not expected_updated_at or session.get("updated_at") != expected_updated_at:
        raise ChatTurnPreconditionFailed("chat session changed before recovery")
    turn = matching or {}
    return {
        "turn_id": turn_id,
        "session_mode": session.get("session_mode"),
        "adapter_kind": session.get("adapter_kind"),
        "managed_member": bool(session.get("managed_agent_id")),
        "last_error_code": session.get("last_error_code"),
        "continue_goal": session.get("continue_goal"),
        "queued_count": sum(t.get("status") == "queued" for t in turns),
        "client_count": sum(t.get("client_turn_id") == client_id for t in turns),
        "event_count": len(events),
        "message_count": sum(m.get("turn_id") == turn.get("turn_id") for m in messages),
        "has_files": bool(turn.get("attachments") or turn.get("uploads")),
        "execution": {k: turn.get(k) is not None for k in (
            "started_at", "first_event_at", "completed_at", "upstream_turn_id", "response", "error_code", "error",
        )},
        "delta_count": turn.get("delta_count"),
    }


def validate_recoverable_attachments(value: object) -> list[dict[str, object]] | None:
    """Return valid recoverable attachments or raise ``QueuedTurnAttachmentRecoveryError``."""
    if value is None:
        return None
    if isinstance(value, list) and all(isinstance(item, dict) and bool(item) for item in value):
        return cast(list[dict[str, object]], value)
    raise QueuedTurnAttachmentRecoveryError(QUEUED_TURN_ATTACHMENTS_INVALID_ERROR)


def as_mapping(value: object) -> Mapping[str, object]:
    """Narrow an arbitrary JSON object to a read-only string-keyed mapping."""
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else {}


def as_dict(value: object) -> dict[str, object]:
    """Copy a mapping value into a mutable dict, preserving concrete dicts as shallow copies."""
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return {}


def as_str(value: object, default: str = "") -> str:
    """Convert non-None scalars to ``str`` while mapping ``None`` to ``default``."""
    return default if value is None else str(value)


def read_chat_json(path: Path) -> dict[str, object]:
    """Read one persisted Chat JSON object while preserving ``chat_store._read_json`` hooks."""
    from . import store as chat_store
    from ..control_plane.collaboration.source_chat_observation import (
        _read_json as default_read_json,
    )

    read_fn = getattr(chat_store, "_read_json", default_read_json)
    raw = read_fn(path) if callable(read_fn) else default_read_json(path)
    return cast(dict[str, object], raw) if isinstance(raw, dict) else {}


def as_int(value: object, default: int = 0) -> int:
    """Return an integer value when numeric (excluding bool), else ``default``."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return default


def is_valid_turn_record(
    payload: object,
    *,
    schema_version: str,
    valid_statuses: AbstractSet[str],
    session_id: str | None = None,
    turn_id: str | None = None,
) -> TypeGuard[dict[str, object]]:
    """Check persistent Chat Turn record structure and lifecycle status."""
    if not isinstance(payload, dict) or payload.get("schema_version") != schema_version:
        return False
    if session_id is not None and payload.get("session_id") != session_id:
        return False
    if turn_id is not None and payload.get("turn_id") != turn_id:
        return False
    status = payload.get("status")
    return isinstance(status, str) and status in valid_statuses


class AdmissionStoreProtocol(Protocol):
    """Subset of Chat store operations used during external steward admission."""

    def resumable_session_candidates(
        self,
        *,
        goal_id: str | None,
        agent_id: str,
        channel_id: str | None = None,
    ) -> list[dict[str, object]]: ...


class AdmissionControllerProtocol(Protocol):
    """Runtime controller attribute exposed on ``ChatConversationBindings``."""

    @property
    def store(self) -> AdmissionStoreProtocol: ...


class ConversationBindingsProtocol(Protocol):
    """Conversation-bindings interface consumed by external Chat ingress admission."""

    path: Path

    @property
    def controller(self) -> AdmissionControllerProtocol | None: ...

    def read(self) -> dict[str, object]: ...

    def resolve(
        self,
        *,
        binding_id: str,
        source_ref: str,
        sender_ref: str,
        private_human_message: bool,
        session_context: dict[str, object] | None = None,
        group_ref: str | None = None,
        topic_ref: str | None = None,
        group_human_message: bool = False,
        include_observation: bool = False,
        origin: str | None = None,
        session: dict[str, object] | None = None,
    ) -> dict[str, object]: ...

    def ensure_delivery_scope(
        self,
        selected: dict[str, object],
        *,
        if_absent: bool = True,
        execute: bool = True,
    ) -> None: ...

    def _ensure_delivery_scope(
        self,
        selected: dict[str, object],
        *,
        if_absent: bool = True,
        execute: bool = True,
    ) -> None: ...


class IngressStoreHostProtocol(Protocol):
    """Store host contract required by ``ChatIngressStore`` queue and receipt helpers."""

    root: Path

    @property
    def _terminal_turn_discovery(self) -> FileChatDiscovery: ...

    @property
    def _strict_terminal_turn_discovery(self) -> FileChatDiscovery: ...

    def _read_verified_client_hint(
        self,
        session_id: str,
        client_turn_id: str,
    ) -> dict[str, object] | None: ...

    def _remember_client_turn_hint(
        self,
        session_id: str,
        client_turn_id: str,
        path: Path,
    ) -> None: ...

    def _session_dir(self, session_id: str) -> Path: ...

    def _session_path(self, session_id: str) -> Path: ...

    def _session_lock(self, session_id: str) -> AbstractContextManager[object]: ...

    def _turn_path(self, session_id: str, turn_id: str) -> Path: ...

    def _locked_turn_path(
        self, session_id: str, turn_id: str, operation: str
    ) -> AbstractContextManager[Path]: ...

    def _event_path(self, session_id: str, turn_id: str) -> Path: ...

    def _ingress_path(self, session_id: str, client_ingress_id: str) -> Path: ...

    def _turn_discovery_rows(
        self,
        session_id: str,
        turns_dir: Path,
        read: Callable[[Path], dict[str, object]],
    ) -> Iterator[tuple[Path, dict[str, object], dict[str, object] | None]]: ...

    def _matched_discovered_turn(
        self,
        session_id: str,
        client_id: str,
        path: Path,
        fresh: dict[str, object] | None,
    ) -> dict[str, object]: ...

    def _strict_ingress_receipt(self, session_id: str, ingress_id: str) -> dict[str, object] | None: ...

    def _recover_queued_turn_input(
        self,
        session_id: str,
        turn: Mapping[str, object],
        *,
        append_message: bool = True,
    ) -> None: ...

    def runtime_activation_lock(self) -> AbstractContextManager[Path]: ...

    def turn_for_client(self, session_id: str, client_turn_id: str) -> dict[str, object] | None: ...

    def queued_turns(
        self,
        session_id: str,
        *,
        strict: bool = False,
        include_reserved: bool = False,
        capacity_at: str | None = None,
    ) -> list[dict[str, object]]: ...

    def queue_steering_lock(self, session_id: str, turn_id: str) -> AbstractContextManager[object]: ...

    def load_session(self, session_id: str) -> dict[str, object] | None: ...

    def load_turn(self, session_id: str, turn_id: str) -> dict[str, object] | None: ...

    def events_after(self, session_id: str, turn_id: str, event_id: str | None) -> list[dict[str, object]]: ...

    def messages(self, session_id: str, *, strict: bool = False) -> list[dict[str, object]]: ...

    def append_event(
        self,
        session_id: str,
        turn_id: str,
        *,
        kind: str,
        payload: dict[str, object],
        buffered: bool = False,
    ) -> dict[str, object]: ...

    def append_message(
        self,
        session_id: str,
        *,
        role: str,
        text: str,
        turn_id: str | None = None,
        attachments: list[dict[str, object]] | None = None,
        uploads: list[dict[str, object]] | None = None,
        origin: str | None = None,
        message_id: str | None = None,
        goal_draft: dict[str, object] | None = None,
        queue_input_revision: int | None = None,
    ) -> dict[str, object]: ...

    def release_active_turn(
        self,
        session_id: str,
        turn_id: str,
        *,
        last_activity_at: str | object = ...,
        last_error_code: str | None | object = ...,
    ) -> bool: ...

    def flush_events(self, session_id: str, turn_id: str) -> int: ...


_HELD_CHAT_LOCKS = threading.local()


_CHAT_ERROR_TYPES: dict[str, type[Exception]] = {
    "chat_key_error": KeyError,
    "chat_value_error": ValueError,
    "chat_runtime_error": RuntimeError,
    "chat_os_error": OSError,
    "chat_file_exists": FileExistsError,
    "chat_attachment_recovery_error": QueuedTurnAttachmentRecoveryError,
    "chat_turn_acceptance_read_error": ChatTurnAcceptanceReadError,
    "chat_turn_precondition_failed": ChatTurnPreconditionFailed,
}


def _restore_source_number_tokens(root: dict[str, object], tokens: object) -> None:
    """Restore exact Python int/float values rounded by JS JSON.stringify on RPC return."""
    if not isinstance(tokens, list):
        return
    for entry in tokens:
        if not (isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], list) and entry[0] and isinstance(entry[1], str)):
            continue
        path, token = entry[0], entry[1]
        cur: object = root
        for seg in path[:-1]:
            cur = (cur.get(seg) if isinstance(cur, dict) and isinstance(seg, str)
                   else cur[seg] if isinstance(cur, list) and type(seg) is int and 0 <= seg < len(cur)
                   else None)
            if cur is None:
                break
        if cur is None:
            continue
        try:
            val: int | float = float(token) if any(c in token for c in ".eE") else int(token)
        except ValueError:
            continue
        leaf = path[-1]
        if isinstance(cur, dict) and isinstance(leaf, str) and leaf in cur:
            cur[leaf] = val
        elif isinstance(cur, list) and type(leaf) is int and 0 <= leaf < len(cur):
            cur[leaf] = val


@contextmanager
def track_held_chat_lock(path: Path) -> Iterator[None]:
    """Bind the exact acquired cross-runtime lock token to this thread."""
    from ..file_lock import cross_runtime_lock_witness

    resolved = str(path.resolve())
    token = str(cross_runtime_lock_witness(path).get("token") or "")
    held: dict[str, list[str]] = getattr(_HELD_CHAT_LOCKS, "tokens", None) or {}
    _HELD_CHAT_LOCKS.tokens = held
    held.setdefault(resolved, []).append(token)
    try:
        yield
    finally:
        if (stack := held.get(resolved)) is not None:
            stack.pop()
            if not stack:
                held.pop(resolved, None)


def current_held_lock_witnesses(paths: Sequence[Path]) -> list[dict[str, object]]:
    """Return lock handoff witnesses ONLY when this thread holds the live token."""
    from ..file_lock import cross_runtime_lock_witness

    held: dict[str, list[str]] | None = getattr(_HELD_CHAT_LOCKS, "tokens", None)
    if not held:
        return []
    out: list[dict[str, object]] = []
    for path in paths:
        if stack := held.get(str(path.resolve())):
            live = cross_runtime_lock_witness(path)
            if live.get("token") != stack[-1]:
                raise RuntimeError("held cross-runtime lock token changed unexpectedly")
            out.append(live)
    return out


def _raise_chat_store_error(exc: Exception, *, on_error_path: Callable[[Path], None] | None = None) -> None:
    from ..chat import ChatMessagePayloadConflictError
    from ..control_plane.runtime.effect_client_errors import EffectRuntimeRejected, EffectRuntimeRemoteError

    if not isinstance(exc, EffectRuntimeRemoteError):
        raise exc
    code, message = exc.diagnostic_code, str(exc)
    details = exc.details if isinstance(exc, EffectRuntimeRejected) else ()
    if code == "chat_os_error" and on_error_path is not None and details and details[0]:
        on_error_path(Path(details[0]))
    if (err_cls := _CHAT_ERROR_TYPES.get(code)) is not None:
        raise err_cls(message) from exc
    if code == "chat_message_conflict":
        msg_id, _, field = (details[0] if details else "").partition(":")
        raise ChatMessagePayloadConflictError(msg_id, field) from exc
    if code == "chat_turn_replay_conflict":
        from ..control_plane.chat_turn_acceptance import ManagedTurnReplayConflictError

        raise ManagedTurnReplayConflictError(message) from exc
    if code in {"chat_session_busy", "chat_session_conflict"}:
        from .store import ChatSessionBusyError, ChatSessionConflictError

        raise (ChatSessionBusyError if code == "chat_session_busy" else ChatSessionConflictError)(message) from exc
    raise exc


def chat_store_transact(
    runtime_root: Path,
    op: str,
    params: Mapping[str, object] | None = None,
    *,
    held_lock_paths: Sequence[Path] = (),
    number_source: object = None,
    drop_cache: Callable[[tuple[str, str]], None] | None = None,
    on_error_path: Callable[[Path], None] | None = None,
) -> dict[str, object]:
    """Dispatch one atomic disk transaction to the TypeScript Chat store owner."""
    from ..control_plane.effect_runtime import (
        CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS, effect_runtime_result,
    )
    from ..control_plane.runtime.effect_client_errors import (
        EffectRuntimeRejected, EffectRuntimeRemoteError, EffectRuntimeResponseAmbiguous,
    )
    from ..control_plane.runtime.tcp_pool import source_number_tokens

    payload: dict[str, object] = {
        "op": op,
        "runtime_root": str(runtime_root.expanduser().resolve()),
        **(dict(params) if params is not None else {}),
    }
    witnesses = current_held_lock_witnesses(held_lock_paths)
    if witnesses:
        payload["held_locks"] = witnesses
    if number_source is not None:
        tokens = source_number_tokens(number_source)
        if tokens:
            payload["source_number_tokens"] = tokens
    try:
        # Keep the bridge connected while canonical writes wait for a lock.
        durable_write = op in {"turn.update", "session.update", "event.append_batch", "turn.checkpoint_progress",
                               "session.handoff_check", "session.handoff_commit", "queue.create"}
        # The transport otherwise creates a private file for every small read.
        # A reply over the frame limit closes the connection without a frame.
        # Only pure reads can be repeated after such an ambiguous response.
        inline = payload["op"] in ("session.load", "session.public", "session.snapshot", "turn.load", "turn.history")
        try:
            raw: object = effect_runtime_result(
                "chat.store.transact", payload, large_local_snapshot=not inline,
                timeout=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS if durable_write else None,
            )
        except (EffectRuntimeResponseAmbiguous, EffectRuntimeRejected) as exc:
            if not inline or (isinstance(exc, EffectRuntimeRejected) and exc.diagnostic_code != "request_too_large"):
                raise
            raw = effect_runtime_result("chat.store.transact", payload, large_local_snapshot=True)
    except EffectRuntimeRemoteError as exc:
        _raise_chat_store_error(exc, on_error_path=on_error_path)
        raise
    result = as_dict(raw)
    _restore_source_number_tokens(result, result.pop("source_number_tokens", None))
    if drop_cache is not None:
        single = result.get("dropped_event_key")
        if isinstance(single, list) and len(single) == 2:
            drop_cache((str(single[0]), str(single[1])))
        multiple = result.get("dropped_keys")
        if isinstance(multiple, list):
            for entry in multiple:
                if isinstance(entry, list) and len(entry) == 2:
                    drop_cache((str(entry[0]), str(entry[1])))
    return result


def store_cache_dropper(host: object) -> Callable[[tuple[str, str]], None] | None:
    """Return the store event-cache drop callback when present."""
    cache = getattr(host, "_event_cache", None)
    drop = getattr(cache, "drop", None)
    return cast(Callable[[tuple[str, str]], None], drop) if callable(drop) else None

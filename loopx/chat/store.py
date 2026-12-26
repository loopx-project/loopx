"""Thin Python facade over the TypeScript owner-local Chat session store."""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Any, Callable
from weakref import WeakValueDictionary

from ..capabilities.native_chat.model_settings import (
    MODEL_SELECTION_UNSET as _MODEL_SELECTION_UNSET,
    normalize_agent_model_id as normalize_agent_model_id,
    normalize_session_model_settings,
)
from ..control_plane.chat_turn_acceptance import AcceptedManagedTurn
from ..control_plane.collaboration.source_chat_observation import (
    CHAT_SESSION_SCHEMA_VERSION as CHAT_SESSION_SCHEMA_VERSION,
    CHAT_TURN_SCHEMA_VERSION as CHAT_TURN_SCHEMA_VERSION,
    _opaque_id as _opaque_id,
    _read_json as _read_json,
)
from ..control_plane.runtime.time import chronology_key
from ..file_lock import (
    LockAcquireTimeoutError,
    LockAcquisitionPolicy,
    exclusive_cross_runtime_file_lock,
    exclusive_mutation_file_lock,
    try_exclusive_file_lock,
    write_json_atomic,
)
from .attachments import ManagedInitialInput, require_text_document_route
from .event_cache import ChatEventCache, ChatEventStreamMixin
from .ingress import ChatIngressStore, SESSION_QUEUE_MAX_PENDING as SESSION_QUEUE_MAX_PENDING, SESSION_QUEUE_TTL_SECONDS as SESSION_QUEUE_TTL_SECONDS
from .ingress_common import (
    LIVE_STEERING_MANAGED_ADAPTER_KINDS as LIVE_STEERING_MANAGED_ADAPTER_KINDS,
    as_dict, attached_live_steering_unavailable as attached_live_steering_unavailable,
    chat_store_transact, session_live_steering_supported as session_live_steering_supported,
    store_cache_dropper, track_held_chat_lock,
)
from .ingress_queue import settle_expired_queued_turns
from .journal import CachedJournalRows, decode_chat_journal
from .steward_uploads import normalize_turn_uploads
from .store_turns import ChatTurnCompletionMixin

CHAT_STORE_SCHEMA_VERSION = "loopx_chat_store_v1"
CHAT_EVENT_SCHEMA_VERSION = "loopx_chat_event_v1"
CHAT_MESSAGE_SCHEMA_VERSION = "loopx_chat_message_v1"
CHAT_INGRESS_SCHEMA_VERSION = "loopx_chat_ingress_receipt_v1"
CHAT_SESSION_MODES = ("managed_runtime", "attached_host")
CHAT_SESSION_MODE_MANAGED, CHAT_SESSION_MODE_ATTACHED = CHAT_SESSION_MODES
RESUMABLE_SESSION_STATES = {"ready", "busy", "stale", "resuming"}
TERMINAL_EVENT_BY_TURN_STATE = {
    "completed": "turn.completed", "interrupted": "turn.interrupted",
    "failed": "turn.failed", "timed_out": "turn.failed",
}
TERMINAL_TURN_STATES = set(TERMINAL_EVENT_BY_TURN_STATE)
TERMINAL_EVENT_KINDS = set(TERMINAL_EVENT_BY_TURN_STATE.values())
REPLAY_ONLY_EVENT_KINDS = {"answer.delta", "assistant.delta", "agent.phase", "turn.activity"}
_SESSION_RELEASE_UNSET = object()


def scheduled_task_completion_request(turn: Mapping[str, Any]) -> dict[str, Any] | None:
    """Find the original request for a reserved calendar result awaiting delivery."""
    request, response = turn.get("loopx_request"), turn.get("response")
    if (turn.get("status") != "completing" or not isinstance(request, dict)
            or request.get("work_kind") != "scheduled_task" or not isinstance(response, dict)):
        return None
    native = response.get("native_loopx")
    return request if isinstance(native, dict) and native.get("status") == "committed" else None


def public_chat_turn(turn: dict[str, Any] | None) -> dict[str, Any] | None:
    if turn is None:
        return None
    reserved = scheduled_task_completion_request(turn) is not None
    return {
        k: v for k, v in turn.items()
        if k not in ("_acceptance", "_automatic_continuation", "_managed_wake_id") and (k != "response" or not reserved)
    }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _session_recency_key(session: dict[str, object]) -> tuple[int, datetime, str]:
    valid, timestamp, raw = chronology_key(session.get("updated_at"))
    return valid, timestamp, "" if valid else raw


def _read_jsonl(path: Path, *, raise_on_error: bool = False, strict: bool = False) -> list[dict[str, Any]]:
    try:
        lines = path.read_bytes().split(b"\n")
    except FileNotFoundError:
        return []
    except OSError:
        if raise_on_error:
            raise
        return []
    return decode_chat_journal(lines, strict=strict)


def _atomic_write_json(path: Path, payload: dict[str, Any], *, preserve_mode: bool = False) -> None:
    write_json_atomic(path, payload, mode=0o600, preserve_mode=preserve_mode, directory_mode=0o700, separators=(",", ":"), indent=None)


def _append_jsonl_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open("a", encoding="utf-8") as handle:
        for payload in rows:
            handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(path, 0o600)


class ChatSessionBusyError(ValueError):
    """A writer temporarily owns the Session snapshot fence."""


class ChatSessionConflictError(ValueError):
    """The Session executor or snapshot changed before update."""


def _wrap_cached_messages(result: Mapping[str, object]) -> list[dict[str, Any]]:
    raw = result.get("messages")
    rows = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
    digest = result.get("journal_sha256")
    return CachedJournalRows(rows, journal_sha256=bytes.fromhex(digest)) if isinstance(digest, str) and len(digest) == 64 else rows


class ChatSessionStore(ChatTurnCompletionMixin, ChatEventStreamMixin, ChatIngressStore):
    """Filesystem store kept outside project and public LoopX run history."""

    def __init__(self, runtime_root: Path, *, startup_maintenance: bool = True, compact_on_init: bool = True) -> None:
        self.root = runtime_root.expanduser().resolve() / "chat"
        self.sessions_root = self.root / "sessions"
        self._session_lock_guard = threading.Lock()
        self._session_locks: WeakValueDictionary[str, threading.Lock] = WeakValueDictionary()
        self._session_maintenance_locks: WeakValueDictionary[str, threading.Lock] = WeakValueDictionary()
        self._event_lock = threading.RLock()
        self._event_cache = ChatEventCache(self._event_lock)
        self._event_pending: dict[tuple[str, str], list[tuple[dict[str, Any], str]]] = {}
        self._event_flush_locks: WeakValueDictionary[tuple[str, str], threading.Lock] = WeakValueDictionary()
        self.sessions_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)
        os.chmod(self.sessions_root, 0o700)
        if startup_maintenance:
            if compact_on_init:
                self.compact_completed_events()
            self._recover_turn_completions()

    def _session_dir(self, session_id: str) -> Path:
        token = _opaque_id(session_id, field="session_id")
        if token in {".", ".."}:
            raise ValueError("session_id must be a compact opaque id")
        return self.sessions_root / token

    def _session_path(self, session_id: str) -> Path:
        return self._session_dir(session_id) / "session.json"

    def _session_lock(self, session_id: str) -> threading.Lock:
        with self._session_lock_guard:
            return self._session_locks.setdefault(_opaque_id(session_id, field="session_id"), threading.Lock())

    @contextmanager
    def _locked_session_path(self, session_id: str, operation: str) -> Iterator[Path]:
        path = self._session_path(session_id)
        with self._session_lock(session_id), exclusive_cross_runtime_file_lock(path, agent_id="loopx-chat", operation=operation), track_held_chat_lock(path):
            yield path

    def _session_maintenance_lock(self, session_id: str) -> threading.Lock:
        with self._session_lock_guard:
            return self._session_maintenance_locks.setdefault(_opaque_id(session_id, field="session_id"), threading.Lock())

    @contextmanager
    def locked_session_maintenance(self, session_id: str, operation: str) -> Iterator[Path]:
        path = self._session_dir(session_id) / ".maintenance"
        with self._session_maintenance_lock(session_id), exclusive_cross_runtime_file_lock(path, agent_id="loopx-chat", operation=operation), track_held_chat_lock(path):
            yield path

    def _turn_path(self, session_id: str, turn_id: str) -> Path:
        return self._session_dir(session_id) / "turns" / f"{_opaque_id(turn_id, field='turn_id')}.json"

    @contextmanager
    def _locked_turn_path(self, session_id: str, turn_id: str, operation: str) -> Iterator[Path]:
        path = self._turn_path(session_id, turn_id)
        with exclusive_cross_runtime_file_lock(path, agent_id="loopx-chat", operation=operation), track_held_chat_lock(path):
            yield path

    def turn_execution_lock_path(self, session_id: str, turn_id: str) -> Path:
        return self._turn_path(session_id, turn_id).with_suffix(".execution")

    def _event_path(self, session_id: str, turn_id: str) -> Path:
        return self._session_dir(session_id) / "turns" / f"{_opaque_id(turn_id, field='turn_id')}.events.jsonl"

    def _ingress_path(self, session_id: str, client_ingress_id: str) -> Path:
        return self._session_dir(session_id) / "ingress" / f"{_opaque_id(client_ingress_id, field='client_ingress_id')}.json"

    def _event_flush_lock(self, key: tuple[str, str]) -> threading.Lock:
        with self._event_lock:
            return self._event_flush_locks.setdefault(key, threading.Lock())

    def _tx(self, op: str, params: Mapping[str, object] | None = None, **kwargs: Any) -> dict[str, object]:
        return chat_store_transact(self.root.parent, op, params, drop_cache=store_cache_dropper(self), **kwargs)

    def _flush_session_events(self, session_id: str) -> None:
        with self._event_lock:
            pending_ids = [tid for (sid, tid) in self._event_pending if sid == session_id]
        for tid in pending_ids:
            self.flush_events(session_id, tid)

    def create_session(
        self, *, goal_id: str | None, goal_instance_id: str | None = None,
        managed_agent_id: str | None = None, managed_workspace_path: str | None = None,
        initial_worktree: tuple[Path, str, str] | None = None, managed_subscription: dict[str, str] | None = None,
        agent_id: str, adapter_kind: str, upstream_thread_id: str, upstream_mode: str = "default",
        channel_id: str | None = None, session_id: str | None = None, session_mode: str = CHAT_SESSION_MODE_MANAGED,
        executor_endpoint_id: str | None = None, host_surface: str | None = None,
        attached_capabilities: dict[str, bool] | None = None, codex_home: str | None = None,
        project_context: dict[str, Any] | None = None, steward_context: dict[str, Any] | None = None,
        agent_model_id: str | None = None, requested_agent_model_id: str | None | object = _MODEL_SELECTION_UNSET,
        requested_agent_reasoning_effort: str | None | object = _MODEL_SELECTION_UNSET,
        codex_chat_configuration: dict[str, Any] | None = None, initial_input: ManagedInitialInput | None = None,
        agent_reasoning_effort: str | None = None, agent_service_tier: str | None = None,
        async_subagent: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        model_settings = normalize_session_model_settings(
            model=agent_model_id, effort=agent_reasoning_effort, tier=agent_service_tier,
            requested_model=requested_agent_model_id, requested_effort=requested_agent_reasoning_effort,
        )
        if codex_chat_configuration is not None:
            from ..capabilities.native_chat.machine_defaults import normalize_codex_chat_defaults
            if agent_id != "codex" or session_mode != CHAT_SESSION_MODE_MANAGED:
                raise ValueError("Codex defaults require a managed Codex Session")
            codex_chat_configuration = normalize_codex_chat_defaults(codex_chat_configuration)
        loop_permission = None
        if managed_agent_id and agent_id == "codex" and adapter_kind == "codex_app_server" and session_mode == CHAT_SESSION_MODE_MANAGED and executor_endpoint_id in (None, "codex"):
            from ..capabilities.native_chat.machine_defaults import new_loop_permission
            loop_permission = new_loop_permission(self.root.parent)
        if initial_input is not None:
            require_text_document_route({"agent_id": agent_id, "session_mode": session_mode, "project_context": project_context, "steward_context": steward_context}, initial_input["attachments"])
        worktree_fields: dict[str, Any] | None = None
        if initial_worktree is not None:
            from ..capabilities.native_chat.managed_worktree import bind_initial_worktree
            probe: dict[str, Any] = {
                "session_id": _opaque_id(session_id or "", field="session_id") if session_id else "",
                "managed_agent_id": managed_agent_id, "managed_workspace_path": managed_workspace_path,
                "session_mode": session_mode, "agent_id": agent_id, "executor_endpoint_id": executor_endpoint_id or agent_id,
                "adapter_kind": adapter_kind, "codex_home": codex_home,
            }
            bind_initial_worktree(self, probe, session_id, initial_worktree)
            worktree_fields = {k: probe[k] for k in ("managed_worktree", "managed_worktree_registration", "managed_worktree_source") if k in probe}
        if async_subagent is not None:
            raise ValueError("async_subagent metadata can only be created via internal async subagent spawn")
        params: dict[str, Any] = {
            "goal_id": goal_id, "goal_instance_id": goal_instance_id, "managed_agent_id": managed_agent_id,
            "managed_workspace_path": managed_workspace_path, "managed_permission_mode": loop_permission,
            "managed_subscription": managed_subscription, "agent_id": agent_id, "adapter_kind": adapter_kind,
            "upstream_thread_id": upstream_thread_id, "upstream_mode": upstream_mode, "channel_id": channel_id,
            "session_id": session_id, "session_mode": session_mode, "executor_endpoint_id": executor_endpoint_id,
            "host_surface": host_surface, "attached_capabilities": attached_capabilities, "codex_home": codex_home,
            "project_context": project_context, "steward_context": steward_context,
            "model_settings": model_settings,
            "codex_chat_configuration": codex_chat_configuration,
            "initial_input": dict(initial_input) if initial_input is not None else None,
            "initial_worktree_fields": worktree_fields,
        }
        return as_dict(self._tx("session.create", params, number_source=params).get("session"))

    def create_async_subagent_session(
        self,
        *,
        session_id: str,
        goal_id: str | None,
        agent_id: str,
        adapter_kind: str,
        upstream_thread_id: str,
        channel_id: str,
        async_subagent: Mapping[str, Any],
        upstream_mode: str = "default",
        session_mode: str = CHAT_SESSION_MODE_MANAGED,
        executor_endpoint_id: str | None = None,
        requested_agent_model_id: str | None | object = _MODEL_SELECTION_UNSET,
        requested_agent_reasoning_effort: str | None | object = _MODEL_SELECTION_UNSET,
    ) -> dict[str, Any]:
        model_settings = normalize_session_model_settings(
            model=None,
            effort=None,
            tier=None,
            requested_model=requested_agent_model_id,
            requested_effort=requested_agent_reasoning_effort,
        )
        params: dict[str, Any] = {
            "session_id": session_id,
            "goal_id": goal_id,
            "agent_id": agent_id,
            "adapter_kind": adapter_kind,
            "upstream_thread_id": upstream_thread_id,
            "upstream_mode": upstream_mode,
            "channel_id": channel_id,
            "session_mode": session_mode,
            "executor_endpoint_id": executor_endpoint_id,
            "async_subagent": dict(async_subagent),
            "model_settings": model_settings,
        }
        return as_dict(self._tx("session.create_async_subagent", params, number_source=params).get("session"))

    def update_async_subagent_callback(
        self,
        session_id: str,
        *,
        expected_callback_state: str | set[str] | list[str] | None = None,
        expected_callback_revision: int | None = None,
        add_settled_turn_id: str | None = None,
        **changes: Any,
    ) -> dict[str, Any]:
        change_dict = dict(changes)
        expected_state_param: str | list[str] | None
        if isinstance(expected_callback_state, set):
            expected_state_param = sorted(expected_callback_state)
        else:
            expected_state_param = expected_callback_state
        params: dict[str, Any] = {
            "session_id": session_id,
            "expected_callback_state": expected_state_param,
            "expected_callback_revision": expected_callback_revision,
            "add_settled_turn_id": add_settled_turn_id,
            "changes": change_dict,
        }
        return as_dict(
            self._tx(
                "session.update_async_subagent_callback",
                params,
                held_lock_paths=(self._session_path(session_id),),
                number_source=change_dict,
            ).get("session")
        )

    def load_session(self, session_id: str) -> dict[str, Any] | None:
        raw = self._tx("session.load", {"session_id": session_id}).get("session")
        return as_dict(raw) if isinstance(raw, dict) else None

    @contextmanager
    def read_session_fenced(self, session_id: str) -> Iterator[dict[str, Any] | None]:
        path = self._session_path(session_id)
        if not path.exists():
            yield None
            return
        lock = self._session_lock(session_id)
        if not lock.acquire(blocking=False):
            raise ChatSessionBusyError("chat session is changing; retry")
        try:
            try:
                with exclusive_mutation_file_lock(
                    path,
                    policy=LockAcquisitionPolicy.SINGLE_FLIGHT,
                    timeout_seconds=0.0,
                    agent_id="loopx-chat",
                    operation="read_session_fenced",
                ):
                    with try_exclusive_file_lock(path, preserve_holder=True) as held:
                        if held is None:
                            raise ChatSessionBusyError("chat session is changing; retry")
                        yield self.load_session(session_id)
            except LockAcquireTimeoutError as exc:
                raise ChatSessionBusyError("chat session is changing; retry") from exc
        finally:
            lock.release()

    def reserve_loopx_outcome_request(self, session_id: str, *, turn_id: str, operation_id: str, request: dict[str, Any]) -> dict[str, Any]:
        params = {"session_id": session_id, "turn_id": turn_id, "operation_id": operation_id, "request": request}
        return as_dict(self._tx("session.reserve_outcome_request", params, number_source=params).get("reservation"))

    def update_session(
        self, session_id: str, *, expected_statuses: set[str] | None = None,
        expected_upstream_thread_id: str | None = None, metadata_review: bool = False,
        expected_updated_at: str | None = None, expected_agent_id: str | None = None,
        quota_recovery: bool = False, preparation_recovery_attempt: int | None = None,
        answer_review_admission: bool = False, **changes: Any,
    ) -> dict[str, Any]:
        change_dict = dict(changes)
        params: dict[str, Any] = {
            "session_id": session_id, "expected_statuses": sorted(expected_statuses) if expected_statuses is not None else None,
            "expected_upstream_thread_id": expected_upstream_thread_id, "metadata_review": metadata_review,
            "expected_updated_at": expected_updated_at, "expected_agent_id": expected_agent_id,
            "quota_recovery": quota_recovery, "preparation_recovery_attempt": preparation_recovery_attempt,
            "answer_review_admission": answer_review_admission, "changes": change_dict,
        }
        return as_dict(self._tx("session.update", params, held_lock_paths=(self._session_path(session_id),), number_source=change_dict).get("session"))

    def bind_managed_worktree(self, expected: dict[str, Any], target: Path, registration: str, *, source: str | None, restored: bool = False) -> None:
        self._tx("session.bind_managed_worktree", {"expected": expected, "target": str(target), "registration": registration, "source": source, "restored": restored}, held_lock_paths=(self._session_path(expected["session_id"]),), number_source=expected)

    def prepare_managed_session_resume(self, session_id: str, *, preserve_active_turn: bool) -> tuple[dict[str, Any], bool]:
        res = self._tx("session.prepare_resume", {"session_id": session_id, "preserve_active_turn": preserve_active_turn}, held_lock_paths=(self._session_path(session_id),))
        return as_dict(res.get("session")), bool(res.get("preserved"))

    def restore_managed_session_if_idle(self, session_id: str, *, upstream_thread_id: str | None = None, upstream_mode: str | None = None) -> dict[str, Any]:
        return as_dict(self._tx("session.restore_if_idle", {"session_id": session_id, "upstream_thread_id": upstream_thread_id, "upstream_mode": upstream_mode}, held_lock_paths=(self._session_path(session_id),)).get("session"))

    def release_active_turn(self, session_id: str, turn_id: str, *, last_activity_at: str | object = _SESSION_RELEASE_UNSET, last_error_code: str | None | object = _SESSION_RELEASE_UNSET) -> bool:
        params: dict[str, Any] = {"session_id": session_id, "turn_id": turn_id, "set_last_activity_at": last_activity_at is not _SESSION_RELEASE_UNSET, "set_last_error_code": last_error_code is not _SESSION_RELEASE_UNSET}
        if last_activity_at is not _SESSION_RELEASE_UNSET:
            params["last_activity_at"] = last_activity_at
        if last_error_code is not _SESSION_RELEASE_UNSET:
            params["last_error_code"] = last_error_code
        return bool(self._tx("session.release_active_turn", params, held_lock_paths=(self._session_path(session_id),)).get("released"))

    def latest_session(self, *, goal_id: str | None, agent_id: str, channel_id: str | None = None) -> dict[str, Any] | None:
        return max(self.resumable_session_candidates(goal_id=goal_id, agent_id=agent_id, channel_id=channel_id), key=_session_recency_key, default=None)

    def resumable_session_candidates(self, *, goal_id: str | None, agent_id: str, channel_id: str | None = None) -> list[dict[str, Any]]:
        return [c for c in self.session_candidates(goal_id=goal_id, agent_id=agent_id, channel_id=channel_id) if c.get("status") in RESUMABLE_SESSION_STATES]

    def session_candidates(self, *, goal_id: str | None, agent_id: str, channel_id: str | None = None) -> list[dict[str, Any]]:
        raw = self._tx("session.candidates", {"goal_id": goal_id, "agent_id": agent_id, "channel_id": channel_id}).get("candidates")
        return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []

    def list_sessions(self, *, goal_id: str | None = None, agent_id: str | None = None, channel_id: str | None = None) -> list[dict[str, Any]]:
        raw = self._tx("session.list", {"goal_id": goal_id, "agent_id": agent_id, "channel_id": channel_id}).get("sessions")
        return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []

    def iter_session_metadata(self, *, goal_id: str | None = None, agent_id: str | None = None, channel_id: str | None = None, on_error: Callable[[Path, Exception], None] | None = None) -> Iterator[tuple[Path, dict[str, Any]]]:
        res = self._tx("session.iter_metadata", {"goal_id": goal_id, "agent_id": agent_id, "channel_id": channel_id})
        if on_error is not None and isinstance(errs := res.get("errors"), list):
            for err in errs:
                if isinstance(err, dict):
                    on_error(Path(str(err.get("path") or "")), OSError(str(err.get("message") or "")) if err.get("kind") == "os" else ValueError(str(err.get("message") or "")))
        if isinstance(entries := res.get("entries"), list):
            for entry in entries:
                if isinstance(entry, dict) and isinstance(entry.get("session"), dict):
                    yield Path(str(entry.get("path") or "")), entry["session"]

    def append_message(
        self, session_id: str, *, role: str, text: str, turn_id: str | None = None,
        attachments: list[dict[str, Any]] | None = None, uploads: list[dict[str, Any]] | None = None,
        origin: str | None = None, message_id: str | None = None, goal_draft: dict[str, Any] | None = None,
        git_changes: dict[str, Any] | None = None,
        return_dispatch_provider: str | None = None, return_source_message_id: str | None = None,
        queue_input_revision: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "session_id": session_id, "role": role, "text": str(text), "turn_id": turn_id,
            "attachments": attachments, "uploads": normalize_turn_uploads(uploads, session_id) if uploads else None,
            "origin": origin, "message_id": message_id, "goal_draft": goal_draft,
            "git_changes": git_changes,
            "return_dispatch_provider": return_dispatch_provider, "return_source_message_id": return_source_message_id,
            "queue_input_revision": queue_input_revision,
        }
        if message_id and origin == "manager_followup":
            m_path = self._session_dir(session_id) / "messages.jsonl"
            with exclusive_cross_runtime_file_lock(m_path, agent_id="loopx-chat", operation="append_chat_message"), track_held_chat_lock(m_path):
                res = self._tx("session.append_message", params, held_lock_paths=(m_path,), number_source=params)
                if res.get("needs_archive_check") is True:
                    from ..capabilities.native_chat.session_archive_read import archived_message
                    from . import require_matching_message_replay
                    session_dir = self._session_dir(session_id)
                    existing = archived_message(session_dir, session_dir.name, str(as_dict(res.get("candidate")).get("message_id")))
                    if existing is not None:
                        require_matching_message_replay(existing, as_dict(res.get("candidate")))
                        return existing
                    res = self._tx("session.append_message", {**params, "archive_checked": True}, held_lock_paths=(m_path,), number_source=params)
                return as_dict(res.get("message"))
        return as_dict(self._tx("session.append_message", params, number_source=params).get("message"))

    def messages(self, session_id: str, *, strict: bool = False) -> list[dict[str, Any]]:
        return _wrap_cached_messages(self._tx("session.messages", {"session_id": session_id, "strict": strict}))

    def _paged_history_messages(self, session_id: str, *, copy_cached: bool = True) -> list[dict[str, Any]]:
        _ = copy_cached
        return self.messages(session_id, strict=True)

    def read_history_message(self, session_id: str, message_id: str, *, include_archived: bool = False) -> dict[str, Any]:
        raw = self._tx("session.read_history_message", {"session_id": session_id, "message_id": message_id}).get("message")
        if isinstance(raw, dict):
            return as_dict(raw)
        if include_archived:
            from ..capabilities.native_chat.session_archive_read import archived_message
            session_dir = self._session_dir(session_id)
            if (archived := archived_message(session_dir, session_dir.name, message_id)) is not None:
                return archived
        raise KeyError("message unavailable")

    def prepared_managed_turn_request(self, session_id: str, *, turn_id: str | None = None, include_accepted_queued: bool = False) -> dict[str, Any] | None:
        raw = self._tx("session.prepared_turn_request", {"session_id": session_id, "turn_id": turn_id, "include_accepted_queued": include_accepted_queued}, held_lock_paths=(self._session_path(session_id),)).get("request")
        return as_dict(raw) if isinstance(raw, dict) else None

    def create_turn(self, session_id: str, *, client_turn_id: str, message: str, attachments: list[dict[str, Any]] | None = None, origin: str = "web", display_message: str | None = None) -> tuple[dict[str, Any], bool]:
        accepted = self.accept_managed_turn(session_id, client_turn_id=client_turn_id, message=message, attachments=attachments, origin=origin, display_message=display_message)
        return accepted.turn, accepted.created

    def accept_managed_turn(
        self, session_id: str, *, client_turn_id: str, message: str,
        attachments: list[dict[str, Any]] | None = None, uploads: list[dict[str, Any]] | None = None,
        origin: str = "web", display_message: str | None = None, loopx_execution: bool = False,
        loopx_request: dict[str, object] | None = None, automatic_continuation: bool | None = None,
        managed_wake_id: str | None = None, expected_updated_at: str | None = None, resume_queued_turn_id: str | None = None,
    ) -> AcceptedManagedTurn:
        normalized_uploads = normalize_turn_uploads(uploads, session_id)
        self._flush_session_events(session_id)
        hint_path = self._lookup_client_turn_hint(session_id, client_turn_id)
        params: dict[str, Any] = {
            "session_id": session_id, "client_turn_id": client_turn_id, "message": message,
            "attachments": attachments, "uploads": normalized_uploads, "origin": origin,
            "display_message": display_message, "loopx_execution": loopx_execution, "loopx_request": loopx_request,
            "automatic_continuation": automatic_continuation, "managed_wake_id": managed_wake_id,
            "expected_updated_at": expected_updated_at, "resume_queued_turn_id": resume_queued_turn_id,
            **({"hint_turn_id": hint_path.stem} if hint_path is not None else {}),
        }
        res = self._tx("session.accept_managed_turn", params, held_lock_paths=(self._session_path(session_id),), number_source=params)
        if isinstance(t_path := res.get("turn_path"), str) and t_path:
            self._remember_client_turn_hint(session_id, _opaque_id(client_turn_id, field="client_turn_id"), Path(t_path))
        reason = res.get("dispatch_reason")
        return AcceptedManagedTurn(turn=as_dict(res.get("turn")), created=bool(res.get("created")), dispatch_required=bool(res.get("dispatch_required")), dispatch_reason=str(reason) if isinstance(reason, str) else None)

    def _settle_expired_queued_turns(
        self,
        session_id: str,
        *,
        now: datetime,
        recover_mutations: bool = False,
        held_lock_paths: tuple[Path, ...] = (),
    ) -> list[dict[str, Any]]:
        return settle_expired_queued_turns(
            self,
            session_id,
            now=now,
            recover_mutations=recover_mutations,
            held_lock_paths=held_lock_paths,
        )

    def claim_next_queued_turn(self, session_id: str, *, host_claim_id: str | None = None, admitted_goal_instance_id: str | None = None, admission_validator: Any | None = None) -> dict[str, Any] | None:
        if admission_validator is None:
            raw = self._tx("session.claim_next_queued_turn", {"session_id": session_id, "host_claim_id": host_claim_id, "admitted_goal_instance_id": admitted_goal_instance_id}, held_lock_paths=(self._session_path(session_id),)).get("turn")
            return as_dict(raw) if isinstance(raw, dict) else None
        with self._locked_session_path(session_id, "claim_session_queue_turn") as session_path:
            pre = self._tx("session.claim_next_queued_turn", {"session_id": session_id, "host_claim_id": host_claim_id, "admitted_goal_instance_id": admitted_goal_instance_id, "precheck_active": True}, held_lock_paths=(session_path,))
            if pre.get("status") == "active_replay" and isinstance(raw_active := pre.get("turn"), dict):
                return as_dict(raw_active)
            if pre.get("status") in {"closed", "active_busy"}:
                return None
            for turn in self._settle_expired_queued_turns(
                session_id,
                now=datetime.now(timezone.utc),
                recover_mutations=True,
                held_lock_paths=(session_path,),
            ):
                turn_id = str(turn["turn_id"])
                try:
                    admission_validator(turn)
                except (ValueError, OSError, KeyError):
                    self.update_turn(session_id, turn_id, status="failed", error_code="external_agent_grant_unavailable", completed_at=utc_now())
                    continue
                res = self._tx("session.claim_next_queued_turn", {"session_id": session_id, "host_claim_id": host_claim_id, "admitted_goal_instance_id": admitted_goal_instance_id, "turn_id": turn_id}, held_lock_paths=(session_path,))
                if isinstance(raw := res.get("turn"), dict):
                    return as_dict(raw)
                if res.get("status") in {"quarantined", "skipped"}:
                    continue
                return None
            return None

    def close_attached_session(self, session_id: str) -> bool:
        return self._close_session_if_idle(session_id, expected_mode=CHAT_SESSION_MODE_ATTACHED, operation="close_attached_chat_session", mode_error="the selected Session is not an attached host session", active_error="attached_session_turn_active", queue_error="attached_session_queue_pending")

    def handoff_managed_session(self, expected: dict[str, Any], receiver: dict[str, Any], *, before_publish: Callable[[], object]) -> dict[str, Any]:
        from ..capabilities.native_chat.managed_handoff import replacement_session
        sid = expected["session_id"]
        with self._locked_session_path(sid, "handoff_managed_session") as path:
            row = as_dict(self._tx("session.handoff_check", {"expected": expected}, held_lock_paths=(path,), number_source=expected).get("session"))
            updated = replacement_session(self, row, receiver)
            before_publish()
            return as_dict(self._tx("session.handoff_commit", {"session_id": sid, "updated": updated}, held_lock_paths=(path,), number_source=updated).get("session"))

    def close_managed_session(self, session_id: str) -> bool:
        return self._close_session_if_idle(session_id, expected_mode=CHAT_SESSION_MODE_MANAGED, operation="close_managed_chat_session", mode_error="the selected Session is an attached host session", active_error="managed_session_turn_active", queue_error="managed_session_queue_pending")

    def _close_session_if_idle(self, session_id: str, *, expected_mode: str, operation: str, mode_error: str, active_error: str, queue_error: str) -> bool:
        _ = operation
        return bool(self._tx("session.close_if_idle", {"session_id": session_id, "expected_mode": expected_mode, "mode_error": mode_error, "active_error": active_error, "queue_error": queue_error}, held_lock_paths=(self._session_path(session_id),)).get("closed"))

    def load_unconsumed_initial_input(self, session_id: str) -> dict[str, Any] | None:
        raw = self._tx("session.load_initial_input", {"session_id": session_id}).get("initial_input")
        return as_dict(raw) if isinstance(raw, dict) else None

    def mark_initial_input_consumed(self, session_id: str, turn_id: str) -> None:
        self._tx("session.consume_initial_input", {"session_id": session_id, "turn_id": turn_id})

    def public_session(self, payload: dict[str, Any]) -> dict[str, Any]:
        return as_dict(self._tx("session.public", {"session": payload}, number_source=payload).get("session"))

    def session_snapshot(self, session_id: str, *, strict_messages: bool = False, copy_messages: bool = True) -> dict[str, Any]:
        _ = copy_messages
        res = self._tx("session.snapshot", {"session_id": session_id, "strict_messages": strict_messages})
        res["messages"] = _wrap_cached_messages(res)
        return res

    def invalidate_session_caches(self, session_id: str, *, archived_turn_ids: tuple[str, ...] = ()) -> None:
        session_token = _opaque_id(session_id, field="session_id")
        self._tx("session.invalidate_caches", {"session_id": session_token})
        for turn_id in archived_turn_ids:
            self._event_cache.drop((session_token, turn_id))

    def archive_session_history(self, session_id: str, *, retain_messages: int = 200, retain_turns: int = 80, archive_id: str | None = None) -> dict[str, Any]:
        from ..capabilities.native_chat.session_archive import archive_session_history
        return archive_session_history(self, session_id, retain_messages=retain_messages, retain_turns=retain_turns, archive_id=archive_id)

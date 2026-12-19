"""Session/turn identity, retry classification, scope storage, and typed protocols."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
import hashlib
import json
from pathlib import Path
import time
from typing import Literal, NoReturn, Protocol, overload

from ...chat_store import ChatSessionStore, _atomic_write_json
from ...control_plane.runtime.time import timestamp_age_at_least
from .steward_followup_reconcile import (
    classify_native_payload_effects,
    has_steward_delivery_output as _has_steward_delivery_output,
    followup_interruption_code,
    terminal_followup_outcome,
    resolve_followup_journal_runtime_root,
)
from .steward_monitor_scope import (
    _MONITOR_TARGET_KEY_RE as _MONITOR_TARGET_KEY_RE,
    normalize_steward_monitor_scope as normalize_steward_monitor_scope,
    read_steward_monitor_scope as read_steward_monitor_scope,
    steward_monitor_scope_lock as steward_monitor_scope_lock,
    steward_monitor_scope_path as steward_monitor_scope_path,
    write_steward_monitor_scope as write_steward_monitor_scope,
    write_steward_monitor_scope_if as write_steward_monitor_scope_if,
)

TARGET = "steward-portfolio-watch"
FOLLOWUP_TARGET_PREFIX = "steward-monitor-followup:"
STEWARD_BACKGROUND_SESSION_PREFIX = "steward.background."
STEWARD_BACKGROUND_CHANNEL_PREFIX = "manager.external.steward.background."
ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS = 60
ADVANCEMENT_ADMISSION_RETRY_SUFFIX = ".admission-retry"
ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX = ".precommit-retry"
ADVANCEMENT_QUOTA_RETRY_PREFIX = ".quota-retry."


class StewardTodoRecord(dict[str, object]):
    """Typed dict container for Steward monitor and follow-up Todo items."""

    @overload
    def __getitem__(
        self,
        key: Literal[
            "todo_id",
            "target_key",
            "next_due_at",
            "status",
            "created_at",
            "updated_at",
            "note",
            "task_class",
            "claimed_by",
            "priority",
        ],
        /,
    ) -> str: ...

    @overload
    def __getitem__(self, key: str, /) -> object: ...

    def __getitem__(self, key: str, /) -> object:
        return super().__getitem__(key)

    @overload
    def get(
        self,
        key: Literal[
            "todo_id",
            "target_key",
            "next_due_at",
            "status",
            "created_at",
            "updated_at",
            "note",
            "task_class",
            "claimed_by",
            "priority",
            "result_hash",
            "text",
            "task_repository",
            "cadence",
            "action_kind",
        ],
        default: str | None = None,
        /,
    ) -> str | None: ...

    @overload
    def get(
        self, key: Literal["resume_ready"], default: bool | None = None, /
    ) -> bool | None: ...

    @overload
    def get(self, key: str, default: object = None, /) -> object: ...

    def get(self, key: str, default: object = None, /) -> object:
        return super().get(key, default)


class StewardTurnRecord(dict[str, object]):
    """Typed dict container for persisted Steward Chat turn records."""

    @overload
    def __getitem__(self, key: Literal["session_id", "turn_id"], /) -> str: ...

    @overload
    def __getitem__(self, key: str, /) -> object: ...

    def __getitem__(self, key: str, /) -> object:
        return super().__getitem__(key)

    @overload
    def get(
        self,
        key: Literal["loopx_request", "response"],
        default: dict[str, object] | None = None,
        /,
    ) -> dict[str, object] | None: ...

    @overload
    def get(
        self,
        key: Literal["status", "error_code", "error", "completed_at"],
        default: str | None = None,
        /,
    ) -> str | None: ...

    @overload
    def get(self, key: str, default: object = None, /) -> object: ...

    def get(self, key: str, default: object = None, /) -> object:
        return super().get(key, default)


class StewardSessionStoreProtocol(Protocol):
    def _locked_session_path(
        self, session_id: str, operation: str
    ) -> AbstractContextManager[Path]: ...

    def create_session(
        self,
        *,
        goal_id: str | None,
        agent_id: str,
        adapter_kind: str,
        upstream_thread_id: str,
        channel_id: str | None = None,
        session_id: str | None = None,
        executor_endpoint_id: str | None = None,
        steward_context: None = None,
    ) -> object: ...

    def load_session(self, session_id: str) -> Mapping[str, object] | None: ...

    def turn_for_client(
        self, session_id: str, client_turn_id: str
    ) -> Mapping[str, object] | None: ...

    def load_turn(
        self, session_id: str, turn_id: str
    ) -> Mapping[str, object] | None: ...

    def queued_turns(self, session_id: str) -> Sequence[Mapping[str, object]]: ...

    def list_sessions(self) -> Sequence[Mapping[str, object]]: ...

    def append_event(
        self,
        session_id: str,
        turn_id: str,
        *,
        kind: str,
        payload: dict[str, object],
    ) -> object: ...


class StewardBindingsProtocol(Protocol):
    path: Path

    def resolve(
        self,
        *,
        binding_id: str,
        session: dict[str, object],
        include_observation: bool,
        origin: str,
        source_ref: object,
        sender_ref: object,
        private_human_message: bool,
        session_context: object,
    ) -> dict[str, object]: ...

    def read(self) -> Mapping[str, object]: ...

    def _core(self, command: str, payload: dict[str, object]) -> dict[str, object]: ...

    def steward_scope(self, session: dict[str, object]) -> list[str] | None: ...


class StewardProjectContextsProtocol(Protocol):
    conversation_bindings: StewardBindingsProtocol


class StewardClosedSignalProtocol(Protocol):
    def is_set(self) -> bool: ...


class StewardControllerProtocol(Protocol):
    registry_path: Path
    coordination_runtime_root: Path
    store: ChatSessionStore
    lock: AbstractContextManager[object]
    closed: StewardClosedSignalProtocol
    project_contexts: StewardProjectContextsProtocol

    def recover_exited_turn(self, session_id: str, turn_id: str | None = None) -> None: ...


class StewardHostProtocol(Protocol):
    def _observe(self, actor: Mapping[str, object]) -> dict[str, object] | None: ...

    def _admit(
        self,
        request: dict[str, object],
        *,
        turn: dict[str, object] | None = None,
        observed: dict[str, object] | None = None,
    ) -> Mapping[str, object]: ...


class StewardMonitorProtocol(Protocol):
    def todos(self, actor: Mapping[str, object]) -> list[StewardTodoRecord]: ...

    def due_monitors(
        self,
        actor: Mapping[str, object],
        *,
        todos: Sequence[StewardTodoRecord] | None = None,
    ) -> list[StewardTodoRecord]: ...

    def runnable_advancement_todos(
        self,
        actor: Mapping[str, object],
        *,
        todos: Sequence[StewardTodoRecord] | None = None,
    ) -> list[StewardTodoRecord]: ...


class StewardReadTodosFn(Protocol):
    def __call__(self, actor: Mapping[str, object]) -> list[StewardTodoRecord]: ...


class StewardAcquireLeaseFn(Protocol):
    def __call__(
        self,
        actor: Mapping[str, object],
        todo: Mapping[str, object],
        key: str,
        *,
        expected_version: int | None = None,
    ) -> dict[str, object]: ...


class StewardReleaseLeaseFn(Protocol):
    def __call__(
        self,
        actor: Mapping[str, object],
        todo: Mapping[str, object],
        lease: Mapping[str, object],
    ) -> None: ...


class StewardNativeCommandFn(Protocol):
    def __call__(
        self, controller: StewardControllerProtocol, argv: list[str]
    ) -> dict[str, object]: ...


def _coerce_turn_record(raw: Mapping[str, object] | None) -> StewardTurnRecord | None:
    if not isinstance(raw, Mapping):
        return None
    return StewardTurnRecord({str(k): v for k, v in raw.items()})


def _coerce_dict(raw: object) -> dict[str, object]:
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): v for k, v in raw.items()}


def steward_background_session_id(binding_id: str) -> str:
    return f"{STEWARD_BACKGROUND_SESSION_PREFIX}{binding_id}"


def steward_background_channel_id(binding_id: str) -> str:
    return f"{STEWARD_BACKGROUND_CHANNEL_PREFIX}{binding_id}"


def actor_steward_binding_id(actor: Mapping[str, object]) -> str | None:
    if actor.get("schema_version") != "loopx_steward_managed_actor_v0":
        return None
    goal_id = str(actor.get("goal_id") or "")
    if not goal_id.startswith("steward-agent-"):
        return None
    return goal_id.removeprefix("steward-agent-") or None


def lookup_steward_monitor_turn(
    store: StewardSessionStoreProtocol,
    binding_id: str | None,
    fallback_session_id: str,
    client_id: str,
) -> StewardTurnRecord | None:
    if binding_id is not None:
        bg_sid = steward_background_session_id(binding_id)
        if store.load_session(bg_sid) is not None:
            found = _coerce_turn_record(store.turn_for_client(bg_sid, client_id))
            if found is not None:
                return found
    return _coerce_turn_record(store.turn_for_client(fallback_session_id, client_id))


def load_steward_monitor_turn_by_id(
    store: StewardSessionStoreProtocol,
    actor: Mapping[str, object],
    turn_id: str,
) -> StewardTurnRecord | None:
    binding_id = actor_steward_binding_id(actor)
    if binding_id is not None:
        bg_sid = steward_background_session_id(binding_id)
        if store.load_session(bg_sid) is not None:
            found = _coerce_turn_record(store.load_turn(bg_sid, turn_id))
            if found is not None:
                return found
    return _coerce_turn_record(store.load_turn(str(actor["session_id"]), turn_id))


def ensure_steward_background_session(
    store: StewardSessionStoreProtocol,
    binding_id: str,
    parent_session: Mapping[str, object],
) -> dict[str, object]:
    from ...chat_store import utc_now

    saved = parent_session.get("steward_context")
    if not isinstance(saved, Mapping):
        raise ValueError("the original steward Session is unavailable")
    bg_sid = steward_background_session_id(binding_id)
    if store.load_session(bg_sid) is None:
        raw_endpoint = parent_session.get("executor_endpoint_id")
        try:
            store.create_session(
                session_id=bg_sid,
                goal_id="loopx-manager",
                agent_id=str(parent_session["agent_id"]),
                adapter_kind=str(parent_session["adapter_kind"]),
                upstream_thread_id=f"steward-watch-{binding_id}",
                channel_id=steward_background_channel_id(binding_id),
                executor_endpoint_id=(
                    raw_endpoint if isinstance(raw_endpoint, str) else None
                ),
                steward_context=None,
            )
        except FileExistsError:
            pass
    parent_scope_id = parent_session.get("manager_authorization_scope_id")
    expected_bg_context = {str(k): v for k, v in saved.items()}
    with store._locked_session_path(
        bg_sid, "ensure_steward_background_session"
    ) as path:
        loaded = store.load_session(bg_sid)
        if loaded is None or loaded.get("status") == "closed":
            raise ValueError("the steward background watch Session is unavailable")
        carrier = {str(k): v for k, v in loaded.items()}
        dirty = False
        if carrier.get("steward_background_context") != expected_bg_context:
            carrier["steward_background_context"] = expected_bg_context
            dirty = True
        if (
            isinstance(parent_scope_id, str)
            and parent_scope_id
            and carrier.get("manager_authorization_scope_id") != parent_scope_id
        ):
            carrier["manager_authorization_scope_id"] = parent_scope_id
            dirty = True
        elif parent_scope_id is None and "manager_authorization_scope_id" in carrier:
            carrier.pop("manager_authorization_scope_id", None)
            dirty = True
        if dirty:
            carrier["updated_at"] = utc_now()
            _atomic_write_json(path, carrier, preserve_mode=True)
        return carrier


class StewardObservationAdapter:
    """A watch reads native state, never an old model context or a new thread."""

    observation_only = True

    def __init__(self, upstream_thread_id: str | None) -> None:
        self.upstream_thread_id = upstream_thread_id

    def healthcheck(self) -> bool:
        return True

    def close_session(self) -> None:
        pass

    def interrupt_turn(self) -> None:
        pass

    def start_turn(self, *_args: object, **_kwargs: object) -> NoReturn:
        raise ValueError("native watch observations do not invoke a model")


def monitor_turn_id(todo: Mapping[str, object]) -> str:
    # The native deadline, not a wall-clock tick, names this attempt. Restart
    # observes its original Core request; it never replays an unknown attempt.
    identity = json.dumps([todo["todo_id"], todo["next_due_at"]], sort_keys=True)
    digest = hashlib.sha256(identity.encode()).hexdigest()[:40]
    return f"monitor.{digest}"


def advancement_turn_id(todo: Mapping[str, object]) -> str:
    """Stable Turn instance identity per Todo revision for Steward follow-ups."""
    stamp = todo.get("updated_at") or todo.get("created_at") or "0"
    note = str(todo.get("note") or "")
    basis: list[object] = [todo["todo_id"], stamp]
    if note.startswith("rearm-followup:"):
        basis.append(note)
    return (
        "advancement."
        + hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()[:40]
    )


_PRE_DISPATCH_ADVANCEMENT_ERROR_CODES = frozenset({
    "resume_failed", "runtime_unavailable", "model_auth_unavailable",
})
_PRE_EXECUTION_STEWARD_LEASE_ERROR_PREFIXES = (
    "the native steward operation was not committed: coordination_operation_identity_mismatch:",
    "the native steward operation was not committed: todo_lease_conflict:",
    "the native steward operation was not committed: version_mismatch:",
)


def _past_precommit_cooldown(turn: Mapping[str, object], now: float | None) -> bool:
    """Return True when a finished turn has passed the precommit retry cooldown."""
    return timestamp_age_at_least(
        turn.get("completed_at"), ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS, now=now,
    )


def _zero_write_advancement_response(
    turn: Mapping[str, object], *, now: float | None = None,
) -> Mapping[str, object] | None:
    """Return native_loopx payload only when a completed Turn wrote zero Steward outputs and passed cooldown."""
    resp = turn.get("response")
    if turn.get("status") != "completed" or not isinstance(resp, Mapping) or _has_steward_delivery_output(turn):
        return None
    nl = resp.get("native_loopx")
    if not isinstance(nl, Mapping) or nl.get("ok") is not False:
        return None
    return nl if _past_precommit_cooldown(turn, now) and classify_native_payload_effects(nl) == "zero_write" else None


def _is_zero_write_wait_advancement_turn(
    turn: Mapping[str, object], *, now: float | None = None,
) -> bool:
    """Return True when a completed follow-up Turn returned result_kind='wait' with zero writes."""
    resp = turn.get("response")
    nl = resp.get("native_loopx") if turn.get("status") == "completed" and isinstance(resp, Mapping) and not _has_steward_delivery_output(turn) else None
    return (
        isinstance(nl, Mapping)
        and _past_precommit_cooldown(turn, now) and nl.get("ok") is True and nl.get("status") == "stopped"
        and nl.get("result_kind") == "wait" and classify_native_payload_effects(nl) == "zero_write"
    )


def _is_zero_effect_pre_model_runtime_error_turn(turn: Mapping[str, object]) -> bool:
    """Return True for deterministic pre-model Steward admission/lease runtime rejections."""
    if turn.get("error_code") != "runtime_error":
        return False
    err = str(turn.get("error") or "")
    if turn.get("first_event_at") is None and err == "the original portfolio changed beyond the prepared steward creation":
        return True
    return err.startswith(_PRE_EXECUTION_STEWARD_LEASE_ERROR_PREFIXES)


def _is_zero_effect_pre_dispatch_failed_turn(turn: Mapping[str, object]) -> bool:
    """Return True for outer Chat/Steward preparation failures before model launch."""
    if (
        turn.get("status") != "failed"
        or turn.get("origin") != "native_loopx"
        or turn.get("loopx_execution") is not True
        or turn.get("response") is not None
        or turn.get("upstream_turn_id") is not None
        or turn.get("delta_count") != 0
    ):
        return False
    if turn.get("error_code") in _PRE_DISPATCH_ADVANCEMENT_ERROR_CODES:
        return turn.get("first_event_at") is None
    return _is_zero_effect_pre_model_runtime_error_turn(turn)


def _is_zero_effect_pre_dispatch_failed_advancement_turn(
    turn: Mapping[str, object], *, now: float | None = None,
) -> bool:
    """Allow bounded retry only for outer Chat/Steward preparation failures before model launch."""
    return _is_zero_effect_pre_dispatch_failed_turn(turn) and _past_precommit_cooldown(turn, now)


def _is_precommit_retryable_advancement_turn(
    turn: Mapping[str, object], *, now: float | None = None,
) -> bool:
    """Allow one delayed retry only when zero kernel/Steward writes occurred."""
    if _is_zero_effect_pre_dispatch_failed_advancement_turn(turn, now=now):
        return True
    nl = _zero_write_advancement_response(turn, now=now)
    if nl is None:
        return False
    from .managed_retry import quota_cooldown_due_ms
    due_ms = quota_cooldown_due_ms(turn)
    now_ms = int((now if now is not None else time.time()) * 1000)
    if due_ms is not None and due_ms > now_ms:
        return False
    effects = nl.get("effects")
    if nl.get("error_code") == "action_selection_required":
        choice = nl.get("agent_selection")
        return (
            nl.get("selection_required") is True and nl.get("resume_turn_key") is None
            and isinstance(choice, Mapping) and choice.get("host_invoked") is True and choice.get("todo_id") is None
            and isinstance(effects, Mapping) and effects.get("host_invoked") is True
        )
    if nl.get("error_code") == "turn_todo_selection_deferred":
        refusal = nl.get("selection_rejection")
        return (
            isinstance(refusal, Mapping) and refusal.get("state") == "deferred"
            and refusal.get("reason_code") == "autonomous_replan"
            and isinstance(effects, Mapping) and effects.get("host_invoked") is True
        )
    return nl.get("status") == "failed" and nl.get("result_kind") in {"validation_failed", "host_failure"}


def _is_zero_effect_selection_deferred_advancement_turn(
    turn: Mapping[str, object], *, now: float | None = None,
) -> bool:
    """Allow bounded retry only for zero-effect pre-host selection deferrals."""
    nl = _zero_write_advancement_response(turn, now=now)
    refusal = nl.get("selection_rejection") if nl is not None else None
    effects = nl.get("effects") if nl is not None else None
    return (
        nl is not None and nl.get("error_code") == "turn_todo_selection_deferred"
        and isinstance(refusal, Mapping) and refusal.get("state") == "deferred"
        and isinstance(effects, Mapping) and effects.get("host_invoked") is False
    )


def _is_cross_executor_host_failure_advancement_turn(
    store: StewardSessionStoreProtocol,
    actor: Mapping[str, object],
    turn: Mapping[str, object],
    *,
    now: float | None = None,
) -> bool:
    """Allow one post-handoff admission retry when .precommit-retry hit host_failure on a prior executor."""
    nl = _zero_write_advancement_response(turn, now=now)
    if nl is None or nl.get("status") != "failed" or nl.get("result_kind") != "host_failure":
        return False
    request = turn.get("loopx_request")
    sid = actor.get("session_id")
    if not isinstance(request, Mapping) or not isinstance(sid, str) or not sid:
        return False
    from .managed_retry import _retry_across_executors
    from .steward_managed_mode import MANAGED_SESSION_EXECUTOR_HOSTS

    session = store.load_session(sid) or {}
    current_host = MANAGED_SESSION_EXECUTOR_HOSTS.get(str(session.get("agent_id") or ""))
    if not current_host or current_host == request.get("host"):
        return False
    return _retry_across_executors(store, actor, request, {**request, "host": current_host})


def _cached_turn_lookup(
    store: StewardSessionStoreProtocol,
    actor: Mapping[str, object],
    token: str,
    cache: dict[str, Mapping[str, object] | None],
    client_id_fn: Callable[[Mapping[str, object], str], str],
) -> Mapping[str, object] | None:
    if token not in cache:
        cache[token] = store.turn_for_client(
            str(actor["session_id"]), client_id_fn(actor, token)
        )
    return cache[token]


def resolve_advancement_attempt_id(
    store: StewardSessionStoreProtocol,
    actor: Mapping[str, object],
    base: str,
    *,
    now: float | None = None,
    cache: dict[str, Mapping[str, object] | None],
    controller: StewardControllerProtocol | None = None,
) -> str | None:
    from .steward_turn import native_steward_client_id

    def reconciled(token: str, turn: Mapping[str, object]) -> bool:
        root, failed = resolve_followup_journal_runtime_root(controller, actor)
        return not failed and terminal_followup_outcome(
            store, actor, token, turn, runtime_root=root,
            pre_dispatch_zero_write=_is_zero_effect_pre_dispatch_failed_turn(turn),
        ) == "zero_write"

    existing = _cached_turn_lookup(
        store, actor, base, cache, native_steward_client_id
    )
    if existing is None:
        return base
    primary_token = base
    if _is_zero_effect_selection_deferred_advancement_turn(existing, now=now):
        if not reconciled(base, existing):
            return None
        primary_token = base + ADVANCEMENT_ADMISSION_RETRY_SUFFIX
        existing = _cached_turn_lookup(
            store, actor, primary_token, cache, native_steward_client_id
        )
        if existing is None:
            return primary_token
    if not _is_precommit_retryable_advancement_turn(existing, now=now) or not reconciled(primary_token, existing):
        return None
    retry_token = primary_token + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX
    retry_existing = _cached_turn_lookup(
        store, actor, retry_token, cache, native_steward_client_id
    )
    if retry_existing is None:
        return retry_token
    if _is_zero_effect_selection_deferred_advancement_turn(
        retry_existing, now=now
    ) or _is_cross_executor_host_failure_advancement_turn(
        store, actor, retry_existing, now=now
    ):
        retry_admission_token = retry_token + ADVANCEMENT_ADMISSION_RETRY_SUFFIX
        found = _cached_turn_lookup(store, actor, retry_admission_token, cache, native_steward_client_id)
        if found is None and reconciled(retry_token, retry_existing):
            return retry_admission_token
    return None


def resolve_advancement_turn_id(
    store: StewardSessionStoreProtocol,
    actor: Mapping[str, object],
    todo: Mapping[str, object],
    *,
    now: float | None = None, controller: StewardControllerProtocol | None = None,
) -> str | None:
    """Resolve the active attempt id or bounded post-cooldown deferral/pre-commit retries."""
    return resolve_advancement_attempt_id(
        store, actor, advancement_turn_id(todo), now=now, cache={}, controller=controller
    )


ADVANCEMENT_ATTEMPT_SUFFIXES = (
    "",
    ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
    ADVANCEMENT_ADMISSION_RETRY_SUFFIX + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX + ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
)


def is_advancement_attempt_suffix(suffix: str) -> bool:
    """Validate canonical advancement retry suffixes including numbered quota retries."""
    if suffix in ADVANCEMENT_ATTEMPT_SUFFIXES:
        return True
    if not suffix.startswith(ADVANCEMENT_QUOTA_RETRY_PREFIX):
        return False
    ordinal = suffix[len(ADVANCEMENT_QUOTA_RETRY_PREFIX):]
    return ordinal.isascii() and ordinal.isdecimal() and not ordinal.startswith("0")


def latest_advancement_attempt(
    store: StewardSessionStoreProtocol,
    actor: Mapping[str, object],
    operation: str,
    cache: dict[str, Mapping[str, object] | None],
) -> tuple[str, Mapping[str, object]] | None:
    """Return the latest persisted attempt (including numbered .quota-retry.N) for one slot."""
    from ...turn_identity import MANAGED_OPERATION_ID_RE
    from .steward_turn import native_steward_client_id

    latest_quota: tuple[str, Mapping[str, object]] | None = None
    attempt = 1
    while True:
        token = f"{operation}{ADVANCEMENT_QUOTA_RETRY_PREFIX}{attempt}"
        if not MANAGED_OPERATION_ID_RE.fullmatch(token):
            break
        expected_client = native_steward_client_id(actor, token)
        turn = _cached_turn_lookup(store, actor, token, cache, native_steward_client_id)
        if turn is None or turn.get("client_turn_id") != expected_client:
            break
        latest_quota = (token, turn)
        attempt += 1
    if latest_quota is not None:
        return latest_quota
    for suffix in reversed(ADVANCEMENT_ATTEMPT_SUFFIXES):
        token = operation + suffix
        turn = cache.get(token)
        if turn is not None:
            return token, turn
    return None


def _open_monitor_followup_attempts(
    store: StewardSessionStoreProtocol, actor: Mapping[str, object], todo: Mapping[str, object], *, now: float | None = None,
) -> list[tuple[str, Mapping[str, object]]] | None:
    from .steward_turn import native_steward_client_id

    if todo.get("status") != "open" or todo.get("task_class") != "advancement_task" or not str(todo.get("target_key") or "").startswith(FOLLOWUP_TARGET_PREFIX):
        return None
    cache: dict[str, Mapping[str, object] | None] = {}
    base = advancement_turn_id(todo)
    if resolve_advancement_attempt_id(store, actor, base, now=now, cache=cache) is not None:
        return None
    attempts = [(base + s, t) for s in ADVANCEMENT_ATTEMPT_SUFFIXES if (t := _cached_turn_lookup(store, actor, base + s, cache, native_steward_client_id)) is not None]
    for token, turn in attempts:
        if followup_interruption_code(turn) and (
            turn.get("client_turn_id") != native_steward_client_id(actor, token)
            or todo.get("claimed_by") != actor.get("agent_id")
            or not todo.get("unblocks_todo_id")
            or todo.get("target_key") != FOLLOWUP_TARGET_PREFIX + str(todo["unblocks_todo_id"])
        ):
            return None
    return attempts or None


def is_exhausted_zero_write_followup_todo(
    store: StewardSessionStoreProtocol, actor: Mapping[str, object], todo: Mapping[str, object], *,
    now: float | None = None, runtime_root: Path | None = None, allow_terminal_rearm: bool = False,
) -> bool:
    """Check the entire attempt chain once, including orphaned native attempts on an unchanged poll."""
    attempts = _open_monitor_followup_attempts(store, actor, todo, now=now)
    if not attempts:
        return False
    for token, turn in attempts:
        if not allow_terminal_rearm and not (
            _is_precommit_retryable_advancement_turn(turn, now=now)
            or _is_zero_effect_selection_deferred_advancement_turn(turn, now=now)
            or _is_zero_write_wait_advancement_turn(turn, now=now)
            or (followup_interruption_code(turn) and _past_precommit_cooldown(turn, now))
        ):
            return False
        if terminal_followup_outcome(
            store, actor, token, turn, runtime_root=runtime_root, todo_id=str(todo["todo_id"]),
            pre_dispatch_zero_write=_is_zero_effect_pre_dispatch_failed_turn(turn),
        ) != "zero_write":
            return False
    return True


def is_terminal_rearmable_followup_todo(
    store: StewardSessionStoreProtocol, actor: Mapping[str, object], todo: Mapping[str, object], *,
    now: float | None = None, runtime_root: Path | None = None,
) -> bool:
    """A fresh signal may also retry other terminal zero-write outcomes."""
    return is_exhausted_zero_write_followup_todo(
        store, actor, todo, now=now, runtime_root=runtime_root, allow_terminal_rearm=True,
    )


def steward_monitor_snapshot_path(
    runtime_root: Path, goal_id: str, todo_id: str
) -> Path:
    return (
        Path(runtime_root).expanduser().resolve()
        / "steward-monitors"
        / goal_id
        / f"{todo_id}.latest.json"
    )


def steward_monitor_delivery_dir(runtime_root: Path, goal_id: str) -> Path:
    safe_goal = str(goal_id or "").strip()
    if not safe_goal or "/" in safe_goal or "\\" in safe_goal or ".." in safe_goal:
        raise ValueError("invalid monitor delivery goal_id")
    return (
        Path(runtime_root).expanduser().resolve()
        / "steward-monitors"
        / safe_goal
        / "deliveries"
    )


_GOVERNANCE_TASK_CONTEXT_KEYS = frozenset({
    "goal_id",
    "agent_identity",
    "execution_profile",
    "task_scope",
    "mode",
    "state",
})


def governance_turn_prompt_authority(authority: Mapping[str, object]) -> dict[str, object]:
    """Project Turn authority to governance-relevant fields without mutating authority."""
    compact = dict(authority)
    compact.pop("vision_continuation_audit", None)
    model_input = compact.get("_model_input")
    if isinstance(model_input, Mapping):
        trimmed_input = dict(model_input)
        task_context = trimmed_input.get("task_context")
        if isinstance(task_context, Mapping):
            trimmed_input["task_context"] = {
                k: v for k, v in task_context.items() if k in _GOVERNANCE_TASK_CONTEXT_KEYS
            }
        compact["_model_input"] = trimmed_input
    return compact

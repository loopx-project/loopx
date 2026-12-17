"""Standardized opaque handle, continuation-cursor, and `worker_session_scope_v0` validation (RFC §5.1, §12 3a)."""

from __future__ import annotations

import base64
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import hashlib
import json
from typing import Any
import unicodedata

from ...public_safe_text import (
    ALL_CATEGORIES,
    CATEGORY_CREDENTIAL_WORD,
    IDENTITY_TOKEN_PATTERN,
    OPAQUE_ID_PATTERN,
    REMOTE_LOCATION_SURFACE_PATTERN,
    SECRET_LIKE_SURFACE_PATTERN,
    classify_private_text,
    find_public_safe_local_path,
)
from .contract import (
    RetrievalReasonCode,
    SessionRetrievalOperation,
    WorkerSessionScope,
    coerce_generation,
    coerce_optional_int,
)

_HANDLE_PRIVATE_CATEGORIES = ALL_CATEGORIES - {CATEGORY_CREDENTIAL_WORD}
_CURSOR_PREFIX = "wsr_cur_v0_"
_DISALLOWED_HANDLE_PREFIXES = ("file:", "http:", "https:", "path:", "s3:", "gs:", "tos:", "hdfs:")


class ScopeValidationError(ValueError):
    """Fail-closed `worker_session_scope_v0` rejection carrying an exact `RetrievalReasonCode`."""

    def __init__(self, reason_code: RetrievalReasonCode, detail: str) -> None:
        super().__init__(f"{reason_code.value}: {detail}")
        self.reason_code = reason_code
        self.detail = detail


def _has_control_or_whitespace(value: str) -> bool:
    for ch in value:
        if ch.isspace() or unicodedata.category(ch).startswith("C"):
            return True
    return False


def _looks_like_path_or_secret(value: str) -> bool:
    lowered = value.casefold()
    if "/" in value or "\\" in value or "~" in value:
        return True
    if ".." in value or "://" in value:
        return True
    if lowered.startswith(_DISALLOWED_HANDLE_PREFIXES):
        return True
    if len(value) >= 2 and value[0].isascii() and value[0].isalpha() and value[1] == ":":
        # Reject Windows drive-letter shapes like `C:foo` or `D:...` while allowing
        # lowercase multi-char scheme prefixes such as `host-session:codex:thread-1`.
        return True
    if find_public_safe_local_path(value) is not None:
        return True
    if REMOTE_LOCATION_SURFACE_PATTERN.search(value) is not None:
        return True
    if SECRET_LIKE_SURFACE_PATTERN.search(value) is not None:
        return True
    if (
        classify_private_text(
            value,
            categories=_HANDLE_PRIVATE_CATEGORIES,
            include_path_gaps=True,
            include_compound_field_assignment=True,
        )
        is not None
    ):
        return True
    return False


def validate_opaque_handle(value: object, *, field_name: str = "session_ref") -> str:
    """Validate an opaque `session_ref` / `binding_ref` / `event_ref` handle (RFC §5.1, §12 3a).

    Rejects empty strings, whitespace/control chars, file paths, traversal segments,
    URLs, and secret/token shapes fail-closed with `RetrievalReasonCode.INVALID_SESSION_REF`.
    """

    if not isinstance(value, str) or not value:
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            f"{field_name} must be a non-empty opaque handle",
        )
    if _has_control_or_whitespace(value):
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            f"{field_name} must not contain whitespace or control characters",
        )
    if _looks_like_path_or_secret(value):
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            f"{field_name} must not carry a path, URL, traversal segment, or credential shape",
        )
    if not OPAQUE_ID_PATTERN.fullmatch(value):
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            f"{field_name} must match the bounded opaque handle grammar",
        )
    if value.startswith(".") or value.endswith("."):
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            f"{field_name} must not start or end with a dot segment",
        )
    return value


def validate_session_ref(value: object) -> str:
    """Shared normalized `session_ref` validator across mailbox, projections, and retrieval (§12 3a)."""

    return validate_opaque_handle(value, field_name="session_ref")


def validate_binding_ref(value: object) -> str:
    """Validate a `locate`-emitted opaque `binding_ref` handle."""

    return validate_opaque_handle(value, field_name="binding_ref")


def validate_event_ref(value: object) -> str:
    """Validate an opaque `event_ref` handle."""

    return validate_opaque_handle(value, field_name="event_ref")


def _validate_identity_field(
    value: object,
    *,
    field_name: str,
    required: bool = False,
) -> str | None:
    if value is None:
        if required:
            raise ScopeValidationError(
                RetrievalReasonCode.MISSING_SCOPE,
                f"{field_name} is required",
            )
        return None
    if not isinstance(value, str):
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            f"{field_name} must be a string",
        )
    if not value.strip():
        if required:
            raise ScopeValidationError(
                RetrievalReasonCode.MISSING_SCOPE,
                f"{field_name} is required",
            )
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            f"{field_name} must not be blank",
        )
    if _has_control_or_whitespace(value) or _looks_like_path_or_secret(value):
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            f"{field_name} must be a safe compact identifier",
        )
    if not IDENTITY_TOKEN_PATTERN.fullmatch(value):
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            f"{field_name} must match the compact identity token grammar",
        )
    return value


def mint_opaque_binding_ref(
    *,
    scope_root: str,
    target_agent_id: str | None,
    session_ref: str,
    session_generation: int | str | None,
    request_id: str | None = None,
    request_revision: int | str | None = None,
    turn_id: str | None = None,
    attempt_id: str | None = None,
) -> str:
    """Mint a deterministic public-safe `binding_ref` pinning exact session & attempt lineage."""

    canonical = json.dumps(
        {
            "scope_root": scope_root,
            "target_agent_id": target_agent_id,
            "session_ref": session_ref,
            "session_generation": session_generation,
            "request_id": request_id,
            "request_revision": request_revision,
            "turn_id": turn_id,
            "attempt_id": attempt_id,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()[:16]
    return f"bind_{digest}"


@dataclass(frozen=True, slots=True)
class ContinuationCursor:
    """Binding-fenced pagination cursor preventing cross-goal/cross-generation mixing."""

    operation: SessionRetrievalOperation
    scope_root: str
    binding_ref: str
    session_ref: str | None
    session_generation: int | str | None
    event_ref: str | None
    offset: int


def encode_continuation_cursor(
    *,
    operation: SessionRetrievalOperation,
    scope_root: str,
    binding_ref: str,
    offset: int,
    session_ref: str | None = None,
    session_generation: int | str | None = None,
    event_ref: str | None = None,
) -> str:
    if offset < 0:
        raise ValueError("cursor offset must be non-negative")
    validate_binding_ref(binding_ref)
    if session_ref is not None:
        validate_session_ref(session_ref)
    if event_ref is not None:
        validate_event_ref(event_ref)
    payload = {
        "v": 0,
        "op": operation.value,
        "scope_root": scope_root,
        "binding_ref": binding_ref,
        "session_ref": session_ref,
        "session_generation": session_generation,
        "event_ref": event_ref,
        "offset": offset,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{_CURSOR_PREFIX}{encoded}"


def decode_continuation_cursor(token: object) -> ContinuationCursor:
    if not isinstance(token, str) or not token.startswith(_CURSOR_PREFIX):
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            "cursor is not a valid worker-session-retrieval v0 continuation token",
        )
    if _has_control_or_whitespace(token):
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            "cursor must not contain whitespace or control characters",
        )
    encoded = token[len(_CURSOR_PREFIX) :]
    if not encoded or len(encoded) > 1024:
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            "cursor token length is invalid",
        )
    padding = "=" * (-len(encoded) % 4)
    try:
        decoded = base64.urlsafe_b64decode((encoded + padding).encode("ascii"))
        payload = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            "cursor token could not be decoded",
        ) from exc
    if not isinstance(payload, Mapping) or payload.get("v") != 0:
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            "cursor version is unsupported",
        )
    try:
        operation = SessionRetrievalOperation(str(payload.get("op") or ""))
    except ValueError as exc:
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            "cursor operation is invalid",
        ) from exc
    scope_root = _validate_identity_field(payload.get("scope_root"), field_name="cursor.scope_root", required=True)
    assert scope_root is not None
    binding_ref = validate_binding_ref(payload.get("binding_ref"))
    session_ref_raw = payload.get("session_ref")
    session_ref = validate_session_ref(session_ref_raw) if session_ref_raw is not None else None
    try:
        session_generation = coerce_generation(payload.get("session_generation"))
    except ValueError as exc:
        raise ScopeValidationError(RetrievalReasonCode.INVALID_SESSION_REF, str(exc)) from exc
    if isinstance(session_generation, str):
        _validate_identity_field(session_generation, field_name="cursor.session_generation")
    event_ref_raw = payload.get("event_ref")
    event_ref = validate_event_ref(event_ref_raw) if event_ref_raw is not None else None
    offset = payload.get("offset")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ScopeValidationError(
            RetrievalReasonCode.INVALID_SESSION_REF,
            "cursor offset must be a non-negative integer",
        )
    return ContinuationCursor(
        operation=operation,
        scope_root=scope_root,
        binding_ref=binding_ref,
        session_ref=session_ref,
        session_generation=session_generation,
        event_ref=event_ref,
        offset=offset,
    )


@dataclass(frozen=True, slots=True)
class KnownBindingLineage:
    """Pre-provider scope & generation lineage pinned to a known `binding_ref`."""

    scope_root: str
    binding_ref: str
    session_ref: str
    session_generation: int | str | None = None
    target_agent_id: str | None = None
    todo_id: str | None = None
    request_id: str | None = None
    request_revision: int | str | None = None
    turn_id: str | None = None
    attempt_id: str | None = None


@dataclass(frozen=True, slots=True)
class ScopeMembershipSnapshot:
    """Optional pre-provider Goal/unit membership index enforcing zero-provider-call fail-closed isolation."""

    known_scope_roots: frozenset[str] = field(default_factory=frozenset)
    registered_agents_by_scope: Mapping[str, frozenset[str]] = field(default_factory=dict)
    todo_scope_owners: Mapping[str, frozenset[str]] = field(default_factory=dict)
    request_scope_owners: Mapping[str, frozenset[str]] = field(default_factory=dict)
    session_scope_owners: Mapping[str, frozenset[str]] = field(default_factory=dict)
    known_bindings: Mapping[str, KnownBindingLineage] = field(default_factory=dict)

    @classmethod
    def from_registry_and_bindings(
        cls,
        *,
        registry: Mapping[str, Any] | None = None,
        bindings: Iterable[KnownBindingLineage] = (),
        scope_declarations: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> ScopeMembershipSnapshot:
        scope_roots: set[str] = set()
        agents_by_scope: dict[str, set[str]] = {}
        todo_owners: dict[str, set[str]] = {}
        request_owners: dict[str, set[str]] = {}
        session_owners: dict[str, set[str]] = {}
        binding_map: dict[str, KnownBindingLineage] = {}

        if isinstance(registry, Mapping):
            raw_goals = registry.get("goals")
            if isinstance(raw_goals, list):
                for goal in raw_goals:
                    if not isinstance(goal, Mapping):
                        continue
                    gid = str(goal.get("id") or "").strip()
                    if not gid:
                        continue
                    scope_roots.add(gid)
                    agents: set[str] = set()
                    for raw_agent in goal.get("registered_agents") or []:
                        if isinstance(raw_agent, str) and raw_agent.strip():
                            agents.add(raw_agent.strip())
                    coord = goal.get("coordination")
                    if isinstance(coord, Mapping):
                        for raw_agent in coord.get("registered_agents") or []:
                            if isinstance(raw_agent, str) and raw_agent.strip():
                                agents.add(raw_agent.strip())
                    if agents:
                        agents_by_scope.setdefault(gid, set()).update(agents)

        if isinstance(scope_declarations, Mapping):
            for root_id, decl in scope_declarations.items():
                root = str(root_id or "").strip()
                if not root or not isinstance(decl, Mapping):
                    continue
                scope_roots.add(root)
                for raw_agent in decl.get("registered_agents") or []:
                    if isinstance(raw_agent, str) and raw_agent.strip():
                        agents_by_scope.setdefault(root, set()).add(raw_agent.strip())
                for raw_todo in decl.get("todo_ids") or []:
                    if isinstance(raw_todo, str) and raw_todo.strip():
                        todo_owners.setdefault(raw_todo.strip(), set()).add(root)
                for raw_req in decl.get("request_ids") or []:
                    if isinstance(raw_req, str) and raw_req.strip():
                        request_owners.setdefault(raw_req.strip(), set()).add(root)
                for raw_sess in decl.get("session_refs") or []:
                    if isinstance(raw_sess, str) and raw_sess.strip():
                        session_owners.setdefault(raw_sess.strip(), set()).add(root)

        for lineage in bindings:
            scope_roots.add(lineage.scope_root)
            binding_map[lineage.binding_ref] = lineage
            session_owners.setdefault(lineage.session_ref, set()).add(lineage.scope_root)
            if lineage.todo_id:
                todo_owners.setdefault(lineage.todo_id, set()).add(lineage.scope_root)
            if lineage.request_id:
                request_owners.setdefault(lineage.request_id, set()).add(lineage.scope_root)

        return cls(
            known_scope_roots=frozenset(scope_roots),
            registered_agents_by_scope={k: frozenset(v) for k, v in agents_by_scope.items()},
            todo_scope_owners={k: frozenset(v) for k, v in todo_owners.items()},
            request_scope_owners={k: frozenset(v) for k, v in request_owners.items()},
            session_scope_owners={k: frozenset(v) for k, v in session_owners.items()},
            known_bindings=binding_map,
        )


def validate_worker_session_scope(
    raw_scope: WorkerSessionScope | Mapping[str, Any],
    *,
    operation: SessionRetrievalOperation,
    event_ref: str | None = None,
    cursor: str | None = None,
    offset: int | None = None,
    membership: ScopeMembershipSnapshot | None = None,
) -> tuple[WorkerSessionScope, ContinuationCursor | None]:
    """Validate `worker_session_scope_v0`, handles, cursor fencing, and membership fail-closed."""

    if isinstance(raw_scope, WorkerSessionScope):
        data: Mapping[str, Any] = {
            "goal_id": raw_scope.goal_id,
            "unit_scope_id": raw_scope.unit_scope_id,
            "caller_agent_id": raw_scope.caller_agent_id,
            "target_agent_id": raw_scope.target_agent_id,
            "binding_ref": raw_scope.binding_ref,
            "session_ref": raw_scope.session_ref,
            "session_generation": raw_scope.session_generation,
            "request_id": raw_scope.request_id,
            "request_revision": raw_scope.request_revision,
            "turn_id": raw_scope.turn_id,
            "attempt_id": raw_scope.attempt_id,
            "todo_id": raw_scope.todo_id,
        }
    elif isinstance(raw_scope, Mapping):
        data = raw_scope
    else:
        raise ScopeValidationError(RetrievalReasonCode.MISSING_SCOPE, "scope must be an object")

    raw_goal_id = data.get("goal_id")
    raw_unit_id = data.get("unit_scope_id")
    if (raw_goal_id is None or (isinstance(raw_goal_id, str) and not raw_goal_id.strip())) and (
        raw_unit_id is None or (isinstance(raw_unit_id, str) and not raw_unit_id.strip())
    ):
        raise ScopeValidationError(
            RetrievalReasonCode.MISSING_SCOPE,
            "goal_id or unit_scope_id is required",
        )
    goal_id = _validate_identity_field(raw_goal_id, field_name="goal_id") if raw_goal_id is not None else None
    unit_scope_id = (
        _validate_identity_field(raw_unit_id, field_name="unit_scope_id")
        if raw_unit_id is not None
        else None
    )
    if goal_id is not None and unit_scope_id is not None and goal_id != unit_scope_id:
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            "goal_id and unit_scope_id cannot name different scope roots",
        )
    caller_agent_id = _validate_identity_field(
        data.get("caller_agent_id"), field_name="caller_agent_id", required=True
    )
    assert caller_agent_id is not None

    # Validate opaque handles first so path/secret-shaped inputs always yield invalid_session_ref.
    raw_binding_ref = data.get("binding_ref")
    binding_ref = validate_binding_ref(raw_binding_ref) if raw_binding_ref is not None else None
    raw_session_ref = data.get("session_ref")
    session_ref = validate_session_ref(raw_session_ref) if raw_session_ref is not None else None
    if event_ref is not None:
        validate_event_ref(event_ref)

    target_agent_id = _validate_identity_field(data.get("target_agent_id"), field_name="target_agent_id")
    todo_id = _validate_identity_field(data.get("todo_id"), field_name="todo_id")
    request_id = _validate_identity_field(data.get("request_id"), field_name="request_id")
    turn_id = _validate_identity_field(data.get("turn_id"), field_name="turn_id")
    attempt_id = _validate_identity_field(data.get("attempt_id"), field_name="attempt_id")

    try:
        session_generation = coerce_generation(data.get("session_generation"))
        request_revision = coerce_optional_int(
            data.get("request_revision"), field_name="request_revision"
        )
    except ValueError as exc:
        raise ScopeValidationError(RetrievalReasonCode.INVALID_SESSION_REF, str(exc)) from exc
    if isinstance(session_generation, str):
        _validate_identity_field(session_generation, field_name="session_generation")

    has_any_selector = any(
        item is not None
        for item in (target_agent_id, binding_ref, session_ref, request_id, todo_id)
    )
    if not has_any_selector:
        raise ScopeValidationError(
            RetrievalReasonCode.MISSING_SCOPE,
            "at least one target selector is required",
        )

    if operation in {
        SessionRetrievalOperation.TIMELINE,
        SessionRetrievalOperation.SEARCH,
        SessionRetrievalOperation.READ_SLICE,
    }:
        has_pinned_binding = binding_ref is not None or (
            session_ref is not None and session_generation is not None
        )
        if not has_pinned_binding:
            raise ScopeValidationError(
                RetrievalReasonCode.MISSING_SCOPE,
                f"{operation.value} requires binding_ref (or session_ref + session_generation)",
            )
    if operation is SessionRetrievalOperation.READ_SLICE and event_ref is None:
        raise ScopeValidationError(
            RetrievalReasonCode.MISSING_SCOPE,
            "read_slice requires event_ref",
        )

    scope = WorkerSessionScope(
        goal_id=goal_id,
        unit_scope_id=unit_scope_id,
        caller_agent_id=caller_agent_id,
        target_agent_id=target_agent_id,
        binding_ref=binding_ref,
        session_ref=session_ref,
        session_generation=session_generation,
        request_id=request_id,
        request_revision=request_revision,
        turn_id=turn_id,
        attempt_id=attempt_id,
        todo_id=todo_id,
    )

    parsed_cursor: ContinuationCursor | None = None
    if cursor is not None:
        parsed_cursor = decode_continuation_cursor(cursor)
        _verify_cursor_fencing(
            scope=scope,
            operation=operation,
            event_ref=event_ref,
            offset=offset,
            cursor=parsed_cursor,
        )

    if membership is not None:
        _verify_membership_isolation(
            scope=scope,
            cursor=parsed_cursor,
            membership=membership,
        )

    return scope, parsed_cursor


def _verify_cursor_fencing(
    *,
    scope: WorkerSessionScope,
    operation: SessionRetrievalOperation,
    event_ref: str | None,
    offset: int | None,
    cursor: ContinuationCursor,
) -> None:
    if cursor.operation is not operation:
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            f"cursor operation `{cursor.operation.value}` does not match `{operation.value}`",
        )
    if cursor.scope_root != scope.scope_root:
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            "cursor scope_root does not match request scope",
        )
    if scope.binding_ref is not None and cursor.binding_ref != scope.binding_ref:
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            "cursor binding_ref does not match request binding_ref",
        )
    if (
        scope.session_ref is not None
        and cursor.session_ref is not None
        and cursor.session_ref != scope.session_ref
    ):
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            "cursor session_ref does not match request session_ref",
        )
    if (
        scope.session_generation is not None
        and cursor.session_generation != scope.session_generation
    ):
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            "cursor session_generation does not match request session_generation",
        )
    if event_ref is not None and cursor.event_ref is not None and cursor.event_ref != event_ref:
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            "cursor event_ref does not match request event_ref",
        )
    if offset is not None and offset != cursor.offset:
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            "explicit offset disagrees with continuation cursor offset",
        )


def _verify_membership_isolation(
    *,
    scope: WorkerSessionScope,
    cursor: ContinuationCursor | None,
    membership: ScopeMembershipSnapshot,
) -> None:
    root = scope.scope_root
    if membership.known_scope_roots and root not in membership.known_scope_roots:
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            f"scope root `{root}` is not registered in the active membership boundary",
        )
    allowed_agents = membership.registered_agents_by_scope.get(root)
    if allowed_agents:
        if scope.caller_agent_id != "operator" and scope.caller_agent_id not in allowed_agents:
            raise ScopeValidationError(
                RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
                f"caller_agent_id `{scope.caller_agent_id}` is not authorized for scope `{root}`",
            )
        if scope.target_agent_id is not None and scope.target_agent_id not in allowed_agents:
            raise ScopeValidationError(
                RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
                f"target_agent_id `{scope.target_agent_id}` does not belong to scope `{root}`",
            )

    for selector_value, owner_map, label in (
        (scope.todo_id, membership.todo_scope_owners, "todo_id"),
        (scope.request_id, membership.request_scope_owners, "request_id"),
        (scope.session_ref, membership.session_scope_owners, "session_ref"),
    ):
        if selector_value is None:
            continue
        owners = owner_map.get(selector_value)
        if owners is not None and root not in owners:
            raise ScopeValidationError(
                RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
                f"{label} `{selector_value}` belongs to another Goal or unit scope",
            )

    if scope.binding_ref is not None and scope.binding_ref in membership.known_bindings:
        lineage = membership.known_bindings[scope.binding_ref]
        _verify_lineage_consistency(scope=scope, cursor=cursor, lineage=lineage)


def _verify_lineage_consistency(
    *,
    scope: WorkerSessionScope,
    cursor: ContinuationCursor | None,
    lineage: KnownBindingLineage,
) -> None:
    if lineage.scope_root != scope.scope_root:
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            "binding_ref belongs to another Goal or unit scope",
        )
    for req_val, pin_val, label in (
        (scope.target_agent_id, lineage.target_agent_id, "target_agent_id"),
        (scope.session_ref, lineage.session_ref, "session_ref"),
        (scope.session_generation, lineage.session_generation, "session_generation"),
        (scope.todo_id, lineage.todo_id, "todo_id"),
        (scope.request_id, lineage.request_id, "request_id"),
        (scope.request_revision, lineage.request_revision, "request_revision"),
        (scope.turn_id, lineage.turn_id, "turn_id"),
        (scope.attempt_id, lineage.attempt_id, "attempt_id"),
    ):
        if req_val is not None and req_val != pin_val:
            raise ScopeValidationError(
                RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
                f"{label} disagrees with the verified binding_ref lineage",
            )
    if (
        cursor is not None
        and cursor.session_generation is not None
        and cursor.session_generation != lineage.session_generation
    ):
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            "cursor session_generation disagrees with verified binding_ref lineage",
        )

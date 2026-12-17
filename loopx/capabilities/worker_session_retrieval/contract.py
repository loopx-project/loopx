"""Typed contract, closed enums, scope model, and dual-surface outputs for worker-session-retrieval (v0)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ...control_plane.runtime.public_safety import validate_public_safe_value

WORKER_SESSION_RETRIEVAL_CAPABILITY_ID = "worker-session-retrieval"
WORKER_SESSION_RETRIEVAL_PACKET_SCHEMA_VERSION = "worker_session_retrieval_v0"
WORKER_SESSION_SCOPE_SCHEMA_VERSION = "worker_session_scope_v0"
WORKER_SESSION_RETRIEVAL_CONTEXT_SCHEMA_VERSION = "worker_session_retrieval_context_v0"
WORKER_SESSION_RETRIEVAL_RECEIPT_SCHEMA_VERSION = "worker_session_retrieval_receipt_v0"
WORKER_SESSION_RETRIEVAL_FIXTURE_SCHEMA_VERSION = "worker_session_retrieval_fixture_v0"

WORKER_SESSION_MAX_CHARS_PER_ITEM = 420
WORKER_SESSION_MAX_SEARCH_TOTAL_CHARS = 3400
WORKER_SESSION_DEFAULT_READ_SLICE_CHARS = 2000
WORKER_SESSION_MAX_READ_SLICE_CHARS = 8000
WORKER_SESSION_DEFAULT_LOCATE_LIMIT = 20
WORKER_SESSION_MAX_LOCATE_LIMIT = 50
WORKER_SESSION_DEFAULT_TIMELINE_LIMIT = 20
WORKER_SESSION_MAX_TIMELINE_LIMIT = 50
WORKER_SESSION_DEFAULT_SEARCH_LIMIT = 10
WORKER_SESSION_MAX_SEARCH_LIMIT = 25


class SessionRetrievalOperation(StrEnum):
    """Closed retrieval operation verbs (RFC §5.2)."""

    LOCATE = "locate"
    TIMELINE = "timeline"
    SEARCH = "search"
    READ_SLICE = "read_slice"


class SessionEventKind(StrEnum):
    """Closed provider-neutral worker session event kinds (RFC §5.2)."""

    ASSISTANT_SUMMARY = "assistant_summary"
    TOOL_CALL = "tool_call"
    TOOL_ERROR = "tool_error"
    STATE_HANDOFF = "state_handoff"
    STATUS_NOTE = "status_note"


class SessionSourceClass(StrEnum):
    """Closed provenance source classes separating live observations from historical indexes (RFC §5.2)."""

    LIVE_HOST_OBSERVATION = "live_host_observation"
    LOCAL_INDEXED_HISTORY = "local_indexed_history"
    EXTERNAL_HISTORICAL_RECALL = "external_historical_recall"


class CoverageState(StrEnum):
    """Closed coverage states preventing silent absence assumptions (RFC §5.2)."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    STALE_INDEX = "stale_index"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    UNAUTHORIZED_SOURCE = "unauthorized_source"


class RetrievalStatus(StrEnum):
    """Closed execution status values for worker-session-retrieval (RFC §5.2)."""

    PREVIEW = "preview"
    COMPLETED = "completed"
    EMPTY = "empty"
    DEGRADED = "degraded"
    SCOPE_REJECTED = "scope_rejected"
    PROVIDER_UNAVAILABLE = "provider_unavailable"


class RetrievalReasonCode(StrEnum):
    """Closed machine-readable reason codes for worker-session-retrieval (RFC §5.2)."""

    OK = "ok"
    PREVIEW_ONLY = "preview_only"
    MISSING_SCOPE = "missing_scope"
    CROSS_SCOPE_MISMATCH = "cross_scope_mismatch"
    INVALID_SESSION_REF = "invalid_session_ref"
    MULTIPLE_BINDINGS = "multiple_bindings"
    TARGET_NOT_FOUND = "target_not_found"
    TARGET_UNREADABLE = "target_unreadable"
    PROVIDER_NOT_CONFIGURED = "provider_not_configured"
    PROVIDER_TIMEOUT = "provider_timeout"
    PROVIDER_ERROR = "provider_error"
    BUDGET_TRUNCATED = "budget_truncated"
    NO_MATCHES = "no_matches"


class RedactionCategory(StrEnum):
    """Closed structured redaction categories recorded in receipts (RFC §5.2)."""

    CREDENTIAL_SECRET = "credential_secret"
    ABSOLUTE_PATH = "absolute_path"
    RAW_ENV_VALUE = "raw_env_value"
    OVERSIZED_PAYLOAD = "oversized_payload"


@dataclass(frozen=True, slots=True)
class WorkerSessionScope:
    """Explicit Goal/unit and work-attempt scope binding (`worker_session_scope_v0`)."""

    goal_id: str | None = None
    unit_scope_id: str | None = None
    caller_agent_id: str = ""
    target_agent_id: str | None = None
    binding_ref: str | None = None
    session_ref: str | None = None
    session_generation: int | str | None = None
    request_id: str | None = None
    request_revision: int | str | None = None
    turn_id: str | None = None
    attempt_id: str | None = None
    todo_id: str | None = None

    @property
    def scope_root(self) -> str:
        return str(self.goal_id or self.unit_scope_id or "")

    @property
    def scope_root_kind(self) -> str:
        if self.goal_id:
            return "goal_id"
        if self.unit_scope_id:
            return "unit_scope_id"
        return "none"

    def with_verified_binding(self, binding: WorkBindingDescriptor) -> WorkerSessionScope:
        """Merge verified work-binding lineage onto this scope without widening selectors."""

        return WorkerSessionScope(
            goal_id=self.goal_id,
            unit_scope_id=self.unit_scope_id,
            caller_agent_id=self.caller_agent_id,
            target_agent_id=binding.target_agent_id or self.target_agent_id,
            binding_ref=binding.binding_ref,
            session_ref=binding.session_ref,
            session_generation=(
                binding.session_generation
                if binding.session_generation is not None
                else self.session_generation
            ),
            request_id=binding.request_id if binding.request_id is not None else self.request_id,
            request_revision=(
                binding.request_revision
                if binding.request_revision is not None
                else self.request_revision
            ),
            turn_id=binding.turn_id if binding.turn_id is not None else self.turn_id,
            attempt_id=binding.attempt_id if binding.attempt_id is not None else self.attempt_id,
            todo_id=binding.todo_id if binding.todo_id is not None else self.todo_id,
        )

    def to_scope_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if self.goal_id is not None:
            payload["goal_id"] = self.goal_id
        if self.unit_scope_id is not None:
            payload["unit_scope_id"] = self.unit_scope_id
        if self.caller_agent_id:
            payload["caller_agent_id"] = self.caller_agent_id
        payload.update(self.to_target_refs_dict())
        return payload

    def to_target_refs_dict(self) -> dict[str, Any]:
        refs: dict[str, Any] = {}
        for key, value in (
            ("target_agent_id", self.target_agent_id),
            ("todo_id", self.todo_id),
            ("binding_ref", self.binding_ref),
            ("session_ref", self.session_ref),
            ("session_generation", self.session_generation),
            ("request_id", self.request_id),
            ("request_revision", self.request_revision),
            ("turn_id", self.turn_id),
            ("attempt_id", self.attempt_id),
        ):
            if value is not None:
                refs[key] = value
        return refs


@dataclass(frozen=True, slots=True)
class WorkBindingDescriptor:
    """Verified opaque work-binding descriptor returned by `locate` and echoed by reads."""

    binding_ref: str
    session_ref: str
    session_generation: int | str | None = None
    target_agent_id: str | None = None
    todo_id: str | None = None
    request_id: str | None = None
    request_revision: int | str | None = None
    turn_id: str | None = None
    attempt_id: str | None = None
    role: str | None = None
    provider_id: str | None = None
    provider_model: str | None = None
    workspace_ref: str | None = None
    observed_at: str | None = None
    source_class: SessionSourceClass = SessionSourceClass.LIVE_HOST_OBSERVATION
    host_observed_state: str | None = None
    coverage_state: CoverageState = CoverageState.COMPLETE
    uncertainty_reason: RetrievalReasonCode | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "binding_ref": self.binding_ref,
            "session_ref": self.session_ref,
            "session_generation": self.session_generation,
            "request_id": self.request_id,
            "request_revision": self.request_revision,
            "turn_id": self.turn_id,
            "attempt_id": self.attempt_id,
            "source_class": self.source_class.value,
            "coverage_state": self.coverage_state.value,
        }
        for key, value in (
            ("target_agent_id", self.target_agent_id),
            ("todo_id", self.todo_id),
            ("role", self.role),
            ("provider_id", self.provider_id),
            ("provider_model", self.provider_model),
            ("workspace_ref", self.workspace_ref),
            ("observed_at", self.observed_at),
            ("host_observed_state", self.host_observed_state),
            (
                "uncertainty_reason",
                self.uncertainty_reason.value if self.uncertainty_reason is not None else None,
            ),
        ):
            if value is not None:
                payload[key] = value
        return payload


@dataclass(frozen=True, slots=True)
class TimelineItem:
    """One compact turn/event skeleton row returned by `timeline`."""

    binding_ref: str
    event_ref: str
    turn_index: int
    event_kind: SessionEventKind
    compact_summary: str
    turn_id: str | None = None
    status: str | None = None
    duration_ms: int | None = None
    truncated: bool = False
    collapsed_count: int = 1

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "binding_ref": self.binding_ref,
            "turn_index": self.turn_index,
            "turn_id": self.turn_id,
            "event_ref": self.event_ref,
            "event_kind": self.event_kind.value,
            "compact_summary": self.compact_summary,
            "truncated": self.truncated,
        }
        if self.status is not None:
            payload["status"] = self.status
        if self.duration_ms is not None:
            payload["duration_ms"] = self.duration_ms
        if self.collapsed_count > 1:
            payload["collapsed_count"] = self.collapsed_count
        return payload


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One bounded snippet hit returned by `search`."""

    binding_ref: str
    event_ref: str
    turn_index: int
    event_kind: SessionEventKind
    source_class: SessionSourceClass
    snippet: str
    score_bucket: str = "exact_match"
    turn_id: str | None = None
    truncated: bool = False
    collapsed_count: int = 1

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "binding_ref": self.binding_ref,
            "event_ref": self.event_ref,
            "turn_index": self.turn_index,
            "turn_id": self.turn_id,
            "event_kind": self.event_kind.value,
            "source_class": self.source_class.value,
            "snippet": self.snippet,
            "score_bucket": self.score_bucket,
            "truncated": self.truncated,
        }
        if self.collapsed_count > 1:
            payload["collapsed_count"] = self.collapsed_count
        return payload


@dataclass(frozen=True, slots=True)
class SliceWindow:
    """One bounded, deterministically paged event slice returned by `read_slice`."""

    binding_ref: str
    event_ref: str
    event_kind: SessionEventKind
    offset: int
    max_chars: int
    total_chars: int
    content: str
    next_offset: int | None = None
    next_cursor: str | None = None
    turn_index: int | None = None
    turn_id: str | None = None
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "binding_ref": self.binding_ref,
            "event_ref": self.event_ref,
            "event_kind": self.event_kind.value,
            "turn_index": self.turn_index,
            "turn_id": self.turn_id,
            "offset": self.offset,
            "max_chars": self.max_chars,
            "total_chars": self.total_chars,
            "content": self.content,
            "next_offset": self.next_offset,
            "next_cursor": self.next_cursor,
            "truncated": self.truncated,
        }


@dataclass(frozen=True, slots=True)
class RetrievalBoundary:
    """Machine-pinned non-authoritative boundary invariants (RFC §5.4 & §12 4a)."""

    advisory_only: bool = True
    grants_new_action_authority: bool = False
    replaces_independent_validator: bool = False
    raw_transcript_persisted: bool = False
    raw_tool_outputs_persisted: bool = False
    credentials_captured: bool = False
    local_paths_captured: bool = False
    writes_loopx_state: bool = False
    spends_quota: bool = False

    def to_dict(self) -> dict[str, bool]:
        if (
            not self.advisory_only
            or self.grants_new_action_authority
            or self.replaces_independent_validator
            or self.raw_transcript_persisted
            or self.raw_tool_outputs_persisted
            or self.credentials_captured
            or self.local_paths_captured
            or self.writes_loopx_state
            or self.spends_quota
        ):
            raise ValueError("RetrievalBoundary cannot widen advisory or zero-write invariants")
        return {
            "advisory_only": True,
            "grants_new_action_authority": False,
            "replaces_independent_validator": False,
            "raw_transcript_persisted": False,
            "raw_tool_outputs_persisted": False,
            "credentials_captured": False,
            "local_paths_captured": False,
            "writes_loopx_state": False,
            "spends_quota": False,
        }


@dataclass(frozen=True, slots=True)
class WorkerSessionRetrievalResult:
    """Dual-surface execution outcome (`worker_session_retrieval_context_v0` + `worker_session_retrieval_receipt_v0`)."""

    ok: bool
    status: RetrievalStatus
    reason_code: RetrievalReasonCode
    operation: SessionRetrievalOperation
    provider_id: str
    source_class: SessionSourceClass
    coverage_state: CoverageState
    scope: WorkerSessionScope
    bindings: tuple[WorkBindingDescriptor, ...] = ()
    timeline_items: tuple[TimelineItem, ...] = ()
    search_hits: tuple[SearchHit, ...] = ()
    slice_window: SliceWindow | None = None
    work_binding: WorkBindingDescriptor | None = None
    next_cursor: str | None = None
    truncated: bool = False
    redaction_categories: tuple[RedactionCategory, ...] = ()
    provider_call_count: int = 0
    latency_ms: int = 0
    fail_open: bool = True
    boundary: RetrievalBoundary = field(default_factory=RetrievalBoundary)

    @property
    def result_count(self) -> int:
        if self.operation is SessionRetrievalOperation.LOCATE:
            return len(self.bindings)
        if self.operation is SessionRetrievalOperation.TIMELINE:
            return len(self.timeline_items)
        if self.operation is SessionRetrievalOperation.SEARCH:
            return len(self.search_hits)
        if self.slice_window is not None and self.slice_window.content:
            return 1
        return 0

    def context_dict(self) -> dict[str, Any]:
        """Transient private reasoning context (`worker_session_retrieval_context_v0`), never persisted."""

        payload: dict[str, Any] = {
            "schema_version": WORKER_SESSION_RETRIEVAL_CONTEXT_SCHEMA_VERSION,
            "advisory_only": True,
            "grants_new_action_authority": False,
            "replaces_independent_validator": False,
            "operation": self.operation.value,
            "source_class": self.source_class.value,
            "coverage_state": self.coverage_state.value,
            "scope": self.scope.to_scope_dict(),
        }
        if self.work_binding is not None:
            payload["work_binding"] = self.work_binding.to_dict()
        if self.operation is SessionRetrievalOperation.LOCATE:
            payload["bindings"] = [item.to_dict() for item in self.bindings]
        elif self.operation is SessionRetrievalOperation.TIMELINE:
            payload["items"] = [item.to_dict() for item in self.timeline_items]
            payload["next_cursor"] = self.next_cursor
        elif self.operation is SessionRetrievalOperation.SEARCH:
            payload["hits"] = [item.to_dict() for item in self.search_hits]
        elif self.operation is SessionRetrievalOperation.READ_SLICE:
            payload["slice"] = self.slice_window.to_dict() if self.slice_window is not None else None
            payload["next_cursor"] = (
                self.slice_window.next_cursor if self.slice_window is not None else None
            )
        return payload

    def receipt_dict(self) -> dict[str, Any]:
        """Public-safe content-free receipt (`worker_session_retrieval_receipt_v0`)."""

        boundary_dict = self.boundary.to_dict()
        receipt_body: dict[str, Any] = {
            "schema_version": WORKER_SESSION_RETRIEVAL_RECEIPT_SCHEMA_VERSION,
            "ok": self.ok,
            "status": self.status.value,
            "reason_code": self.reason_code.value,
            "operation": self.operation.value,
            "provider_id": self.provider_id,
            "source_class": self.source_class.value,
            "coverage_state": self.coverage_state.value,
            "goal_id": self.scope.goal_id,
            "caller_agent_id": self.scope.caller_agent_id or None,
            "target_refs": self.scope.to_target_refs_dict(),
            "result_count": self.result_count,
            "truncated": self.truncated,
            "redaction_categories": [item.value for item in self.redaction_categories],
            "provider_call_count": max(0, int(self.provider_call_count)),
            "latency_ms": max(0, int(self.latency_ms)),
        }
        if self.scope.unit_scope_id is not None:
            receipt_body["unit_scope_id"] = self.scope.unit_scope_id
        validate_public_safe_value(receipt_body, path="worker_session_retrieval_receipt")
        receipt_body["boundary"] = boundary_dict
        return receipt_body

    def public_packet(self) -> dict[str, Any]:
        return self.receipt_dict()

    def to_packet(self, *, include_context: bool = True) -> dict[str, Any]:
        receipt = self.receipt_dict()
        packet: dict[str, Any] = {
            "schema_version": WORKER_SESSION_RETRIEVAL_PACKET_SCHEMA_VERSION,
            "ok": self.ok,
            "status": self.status.value,
            "reason_code": self.reason_code.value,
            "operation": self.operation.value,
            "execute_required_for_read": True,
            "fail_open": self.fail_open,
            "user_gate_required": False,
            "provider_call_count": receipt["provider_call_count"],
            "receipt": receipt,
        }
        if include_context:
            packet["context"] = self.context_dict()
        return packet


def coerce_generation(value: object) -> int | str | None:
    """Normalize an integer or compact generation marker without guessing."""

    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("session_generation cannot be a boolean")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("session_generation must be non-negative")
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        if stripped.isascii() and stripped.isdigit():
            return int(stripped)
        return value
    raise ValueError("session_generation must be an integer or string")


def coerce_optional_int(value: object, *, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} cannot be a boolean")
    if isinstance(value, int):
        if value < 0:
            raise ValueError(f"{field_name} must be non-negative")
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        if stripped.isascii() and stripped.isdigit():
            return int(stripped)
    raise ValueError(f"{field_name} must be a non-negative integer")


def mapping_or_empty(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}

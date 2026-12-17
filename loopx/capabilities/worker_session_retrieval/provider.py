"""Provider-neutral `SessionRetrievalProvider` SPI, deterministic fixture provider, and M0 execution engine."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
import time
from typing import Any, Protocol

from .contract import (
    WORKER_SESSION_DEFAULT_LOCATE_LIMIT,
    WORKER_SESSION_DEFAULT_READ_SLICE_CHARS,
    WORKER_SESSION_DEFAULT_SEARCH_LIMIT,
    WORKER_SESSION_DEFAULT_TIMELINE_LIMIT,
    WORKER_SESSION_MAX_LOCATE_LIMIT,
    WORKER_SESSION_MAX_SEARCH_LIMIT,
    WORKER_SESSION_MAX_TIMELINE_LIMIT,
    WORKER_SESSION_RETRIEVAL_FIXTURE_SCHEMA_VERSION,
    CoverageState,
    RedactionCategory,
    RetrievalReasonCode,
    RetrievalStatus,
    SearchHit,
    SessionEventKind,
    SessionRetrievalOperation,
    SessionSourceClass,
    SliceWindow,
    TimelineItem,
    WorkBindingDescriptor,
    WorkerSessionRetrievalResult,
    WorkerSessionScope,
    coerce_generation,
    coerce_optional_int,
    mapping_or_empty,
)
from .handles import (
    KnownBindingLineage,
    ScopeMembershipSnapshot,
    ScopeValidationError,
    encode_continuation_cursor,
    mint_opaque_binding_ref,
    validate_binding_ref,
    validate_event_ref,
    validate_session_ref,
    validate_worker_session_scope,
)
from .redaction import (
    RawEventForCollapse,
    bound_redacted_text,
    clamp_item_char_budget,
    clamp_read_slice_budget,
    collapse_error_retry_storms,
    enforce_search_total_char_cap,
    merge_redaction_categories,
    redact_session_text,
)

UNCONFIGURED_PROVIDER_ID = "none"


class ProviderTimeoutError(TimeoutError):
    """Raised when a `SessionRetrievalProvider` exceeds its bounded read deadline."""


class ProviderUnavailableError(RuntimeError):
    """Raised when an optional `SessionRetrievalProvider` or its index is unavailable."""


@dataclass(frozen=True, slots=True)
class ProviderRawEvent:
    """Raw provider-scoped event before capability-level redaction and budget enforcement."""

    event_ref: str
    turn_index: int
    event_kind: SessionEventKind
    summary: str = ""
    content: str = ""
    turn_id: str | None = None
    status: str | None = None
    duration_ms: int | None = None
    observed_at: str | None = None
    score_bucket: str = "exact_match"
    collapsed_count: int = 1


@dataclass(frozen=True, slots=True)
class ProviderLocateResponse:
    """Provider output for `locate`."""

    bindings: tuple[WorkBindingDescriptor, ...] = ()
    source_class: SessionSourceClass = SessionSourceClass.LIVE_HOST_OBSERVATION
    coverage_state: CoverageState = CoverageState.COMPLETE
    reason_code: RetrievalReasonCode | None = None
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class ProviderTimelineResponse:
    """Provider output for `timeline`."""

    work_binding: WorkBindingDescriptor | None = None
    events: tuple[ProviderRawEvent, ...] = ()
    next_offset: int | None = None
    source_class: SessionSourceClass = SessionSourceClass.LIVE_HOST_OBSERVATION
    coverage_state: CoverageState = CoverageState.COMPLETE
    reason_code: RetrievalReasonCode | None = None
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class ProviderSearchResponse:
    """Provider output for `search`."""

    work_binding: WorkBindingDescriptor | None = None
    events: tuple[ProviderRawEvent, ...] = ()
    source_class: SessionSourceClass = SessionSourceClass.LIVE_HOST_OBSERVATION
    coverage_state: CoverageState = CoverageState.COMPLETE
    reason_code: RetrievalReasonCode | None = None
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class ProviderSliceResponse:
    """Provider output for `read_slice`."""

    work_binding: WorkBindingDescriptor | None = None
    event: ProviderRawEvent | None = None
    source_class: SessionSourceClass = SessionSourceClass.LIVE_HOST_OBSERVATION
    coverage_state: CoverageState = CoverageState.COMPLETE
    reason_code: RetrievalReasonCode | None = None
    truncated: bool = False


class SessionRetrievalProvider(Protocol):
    """Read-only Service Provider Interface for scoped worker session retrieval (RFC §5.6)."""

    provider_id: str

    def locate(
        self,
        scope: WorkerSessionScope,
        *,
        limit: int,
        timeout_seconds: float,
    ) -> ProviderLocateResponse: ...

    def timeline(
        self,
        scope: WorkerSessionScope,
        *,
        limit: int,
        offset: int,
        since: str | None,
        until: str | None,
        timeout_seconds: float,
    ) -> ProviderTimelineResponse: ...

    def search(
        self,
        scope: WorkerSessionScope,
        *,
        query: str,
        event_kinds: tuple[SessionEventKind, ...],
        limit: int,
        max_chars_per_hit: int,
        timeout_seconds: float,
    ) -> ProviderSearchResponse: ...

    def read_slice(
        self,
        scope: WorkerSessionScope,
        *,
        event_ref: str,
        offset: int,
        max_chars: int,
        timeout_seconds: float,
    ) -> ProviderSliceResponse: ...


class SessionRetrievalProviderRouter:
    """Single-provider-per-source-class routing guard (RFC §5.6)."""

    def __init__(self) -> None:
        self._routes: dict[SessionSourceClass, SessionRetrievalProvider] = {}

    def register(
        self,
        source_class: SessionSourceClass,
        provider: SessionRetrievalProvider,
    ) -> None:
        existing = self._routes.get(source_class)
        if existing is not None:
            raise ValueError(
                f"duplicate SessionRetrievalProvider for `{source_class.value}`: "
                f"`{existing.provider_id}` and `{provider.provider_id}`"
            )
        self._routes[source_class] = provider

    def resolve(
        self,
        source_class: SessionSourceClass = SessionSourceClass.LIVE_HOST_OBSERVATION,
    ) -> SessionRetrievalProvider | None:
        return self._routes.get(source_class)


@dataclass(frozen=True, slots=True)
class _FixtureBindingEntry:
    scope_root: str
    goal_id: str | None
    unit_scope_id: str | None
    descriptor: WorkBindingDescriptor
    readable: bool = True
    events: tuple[RawEventForCollapse, ...] = field(default_factory=tuple)


def _parse_iso_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _effective_binding_coverage(
    *,
    declared: CoverageState,
    source_class: SessionSourceClass,
    session_generation: int | str | None,
    request_id: str | None,
    request_revision: int | str | None,
    turn_id: str | None,
    attempt_id: str | None,
    legacy_missing_lineage: bool,
) -> CoverageState:
    """Degrade unverified/legacy missing-lineage records to `partial` rather than guessing (RFC §5.1 rule 3)."""

    if declared is not CoverageState.COMPLETE:
        return declared
    missing_attempt_lineage = (
        legacy_missing_lineage
        or session_generation is None
        or (request_id is not None and request_revision is None)
        or (turn_id is not None and attempt_id is None)
        or (
            source_class is not SessionSourceClass.LIVE_HOST_OBSERVATION
            and (request_revision is None or attempt_id is None)
        )
    )
    if missing_attempt_lineage:
        return CoverageState.PARTIAL
    return CoverageState.COMPLETE


class FixtureSessionRetrievalProvider:
    """Deterministic offline `SessionRetrievalProvider` backed by a public-safe JSON snapshot."""

    def __init__(self, snapshot: Mapping[str, Any]) -> None:
        if not isinstance(snapshot, Mapping):
            raise ValueError("fixture snapshot must be a JSON object")
        schema_version = snapshot.get("schema_version")
        if (
            schema_version is not None
            and schema_version != WORKER_SESSION_RETRIEVAL_FIXTURE_SCHEMA_VERSION
        ):
            raise ValueError(
                f"fixture schema_version must be `{WORKER_SESSION_RETRIEVAL_FIXTURE_SCHEMA_VERSION}`"
            )
        self.provider_id = str(snapshot.get("provider_id") or "fixture-session-store").strip()
        if not self.provider_id:
            raise ValueError("fixture provider_id must be non-empty")
        self._simulate_error = str(snapshot.get("simulate_error") or "").strip() or None
        self._scope_declarations = mapping_or_empty(snapshot.get("scope_declarations"))
        self.call_count = 0
        self._entries = self._parse_entries(snapshot.get("bindings") or [])

    def _parse_entries(self, raw_bindings: object) -> tuple[_FixtureBindingEntry, ...]:
        if not isinstance(raw_bindings, Sequence) or isinstance(raw_bindings, (str, bytes)):
            raise ValueError("fixture bindings must be an array")
        parsed: list[_FixtureBindingEntry] = []
        seen_binding_refs: set[str] = set()
        for raw in raw_bindings:
            if not isinstance(raw, Mapping):
                raise ValueError("each fixture binding must be an object")
            goal_id = str(raw["goal_id"]).strip() if raw.get("goal_id") is not None else None
            unit_scope_id = (
                str(raw["unit_scope_id"]).strip() if raw.get("unit_scope_id") is not None else None
            )
            scope_root = str(goal_id or unit_scope_id or "").strip()
            if not scope_root:
                raise ValueError("fixture binding requires goal_id or unit_scope_id")
            session_ref = validate_session_ref(raw.get("session_ref"))
            session_generation = coerce_generation(raw.get("session_generation"))
            target_agent_id = (
                str(raw["target_agent_id"]).strip()
                if raw.get("target_agent_id") is not None
                else None
            )
            todo_id = str(raw["todo_id"]).strip() if raw.get("todo_id") is not None else None
            request_id = (
                str(raw["request_id"]).strip() if raw.get("request_id") is not None else None
            )
            request_revision = coerce_optional_int(
                raw.get("request_revision"), field_name="request_revision"
            )
            turn_id = str(raw["turn_id"]).strip() if raw.get("turn_id") is not None else None
            attempt_id = (
                str(raw["attempt_id"]).strip() if raw.get("attempt_id") is not None else None
            )
            raw_binding_ref = raw.get("binding_ref")
            binding_ref = (
                validate_binding_ref(raw_binding_ref)
                if raw_binding_ref is not None
                else mint_opaque_binding_ref(
                    scope_root=scope_root,
                    target_agent_id=target_agent_id,
                    session_ref=session_ref,
                    session_generation=session_generation,
                    request_id=request_id,
                    request_revision=request_revision,
                    turn_id=turn_id,
                    attempt_id=attempt_id,
                )
            )
            if binding_ref in seen_binding_refs:
                raise ValueError(f"duplicate fixture binding_ref `{binding_ref}`")
            seen_binding_refs.add(binding_ref)

            source_class = SessionSourceClass(
                str(raw.get("source_class") or SessionSourceClass.LIVE_HOST_OBSERVATION.value)
            )
            declared_coverage = CoverageState(
                str(raw.get("coverage_state") or CoverageState.COMPLETE.value)
            )
            readable = bool(raw.get("readable", True)) and not bool(raw.get("unreadable", False))
            if declared_coverage is CoverageState.UNAUTHORIZED_SOURCE:
                readable = False
            coverage_state = _effective_binding_coverage(
                declared=declared_coverage,
                source_class=source_class,
                session_generation=session_generation,
                request_id=request_id,
                request_revision=request_revision,
                turn_id=turn_id,
                attempt_id=attempt_id,
                legacy_missing_lineage=bool(raw.get("legacy_missing_lineage", False)),
            )
            if not readable and coverage_state is CoverageState.COMPLETE:
                coverage_state = CoverageState.PARTIAL

            descriptor = WorkBindingDescriptor(
                binding_ref=binding_ref,
                session_ref=session_ref,
                session_generation=session_generation,
                target_agent_id=target_agent_id,
                todo_id=todo_id,
                request_id=request_id,
                request_revision=request_revision,
                turn_id=turn_id,
                attempt_id=attempt_id,
                role=str(raw["role"]).strip() if raw.get("role") is not None else None,
                provider_id=str(raw.get("provider_id") or self.provider_id).strip(),
                provider_model=(
                    str(raw["provider_model"]).strip()
                    if raw.get("provider_model") is not None
                    else None
                ),
                workspace_ref=(
                    str(raw["workspace_ref"]).strip()
                    if raw.get("workspace_ref") is not None
                    else None
                ),
                observed_at=(
                    str(raw["observed_at"]).strip()
                    if raw.get("observed_at") is not None
                    else None
                ),
                source_class=source_class,
                host_observed_state=(
                    str(raw["host_observed_state"]).strip()
                    if raw.get("host_observed_state") is not None
                    else None
                ),
                coverage_state=coverage_state,
                uncertainty_reason=(
                    RetrievalReasonCode.TARGET_UNREADABLE if not readable else None
                ),
            )
            events = self._parse_events(raw.get("events") or [])
            parsed.append(
                _FixtureBindingEntry(
                    scope_root=scope_root,
                    goal_id=goal_id,
                    unit_scope_id=unit_scope_id,
                    descriptor=descriptor,
                    readable=readable,
                    events=events,
                )
            )
        return tuple(parsed)

    def _parse_events(self, raw_events: object) -> tuple[RawEventForCollapse, ...]:
        if not isinstance(raw_events, Sequence) or isinstance(raw_events, (str, bytes)):
            raise ValueError("fixture events must be an array")
        items: list[RawEventForCollapse] = []
        for idx, raw in enumerate(raw_events):
            if not isinstance(raw, Mapping):
                raise ValueError("each fixture event must be an object")
            event_ref = validate_event_ref(raw.get("event_ref"))
            turn_index_raw = raw.get("turn_index", idx + 1)
            turn_index = coerce_optional_int(turn_index_raw, field_name="turn_index")
            assert turn_index is not None
            event_kind = SessionEventKind(str(raw.get("event_kind")))
            summary = str(raw.get("summary") or raw.get("compact_summary") or "")
            content = str(raw.get("content") or summary)
            duration_ms = coerce_optional_int(raw.get("duration_ms"), field_name="duration_ms")
            items.append(
                RawEventForCollapse(
                    event_ref=event_ref,
                    turn_index=turn_index,
                    turn_id=str(raw["turn_id"]).strip() if raw.get("turn_id") is not None else None,
                    event_kind=event_kind,
                    status=str(raw["status"]).strip() if raw.get("status") is not None else None,
                    duration_ms=duration_ms,
                    observed_at=(
                        str(raw["observed_at"]).strip()
                        if raw.get("observed_at") is not None
                        else None
                    ),
                    summary=summary,
                    content=content,
                )
            )
        return tuple(items)

    def membership_snapshot(
        self,
        *,
        registry: Mapping[str, Any] | None = None,
    ) -> ScopeMembershipSnapshot:
        lineages = [
            KnownBindingLineage(
                scope_root=entry.scope_root,
                binding_ref=entry.descriptor.binding_ref,
                session_ref=entry.descriptor.session_ref,
                session_generation=entry.descriptor.session_generation,
                target_agent_id=entry.descriptor.target_agent_id,
                todo_id=entry.descriptor.todo_id,
                request_id=entry.descriptor.request_id,
                request_revision=entry.descriptor.request_revision,
                turn_id=entry.descriptor.turn_id,
                attempt_id=entry.descriptor.attempt_id,
            )
            for entry in self._entries
        ]
        return ScopeMembershipSnapshot.from_registry_and_bindings(
            registry=registry,
            bindings=lineages,
            scope_declarations=self._scope_declarations,
        )

    def _begin_call(self, timeout_seconds: float) -> None:
        self.call_count += 1
        if timeout_seconds <= 0:
            raise ProviderTimeoutError("provider deadline expired before read")
        if self._simulate_error == "timeout":
            raise ProviderTimeoutError("simulated session retrieval provider timeout")
        if self._simulate_error == "unavailable":
            raise ProviderUnavailableError("simulated session retrieval provider unavailable")
        if self._simulate_error == "error":
            raise RuntimeError("simulated unexpected session retrieval provider fault")

    def _matching_entries(self, scope: WorkerSessionScope) -> list[_FixtureBindingEntry]:
        matched: list[_FixtureBindingEntry] = []
        for entry in self._entries:
            if entry.scope_root != scope.scope_root:
                continue
            desc = entry.descriptor
            if scope.binding_ref is not None and desc.binding_ref != scope.binding_ref:
                continue
            if scope.target_agent_id is not None and desc.target_agent_id != scope.target_agent_id:
                continue
            if scope.session_ref is not None and desc.session_ref != scope.session_ref:
                continue
            if (
                scope.session_generation is not None
                and desc.session_generation != scope.session_generation
            ):
                continue
            if scope.todo_id is not None and desc.todo_id != scope.todo_id:
                continue
            if scope.request_id is not None and desc.request_id != scope.request_id:
                continue
            if (
                scope.request_revision is not None
                and desc.request_revision != scope.request_revision
            ):
                continue
            if scope.turn_id is not None and desc.turn_id != scope.turn_id:
                continue
            if scope.attempt_id is not None and desc.attempt_id != scope.attempt_id:
                continue
            matched.append(entry)
        return matched

    def locate(
        self,
        scope: WorkerSessionScope,
        *,
        limit: int,
        timeout_seconds: float,
    ) -> ProviderLocateResponse:
        self._begin_call(timeout_seconds)
        matched = self._matching_entries(scope)
        if not matched:
            return ProviderLocateResponse(
                bindings=(),
                reason_code=RetrievalReasonCode.TARGET_NOT_FOUND,
                coverage_state=CoverageState.COMPLETE,
            )
        truncated = len(matched) > limit
        selected = matched[:limit]
        multiple = len(matched) > 1
        any_unreadable = any(not item.readable for item in selected)
        all_unreadable = all(not item.readable for item in selected)

        descriptors: list[WorkBindingDescriptor] = []
        for item in selected:
            desc = item.descriptor
            uncertainty = desc.uncertainty_reason
            if uncertainty is None and multiple:
                uncertainty = RetrievalReasonCode.MULTIPLE_BINDINGS
            descriptors.append(
                WorkBindingDescriptor(
                    binding_ref=desc.binding_ref,
                    session_ref=desc.session_ref,
                    session_generation=desc.session_generation,
                    target_agent_id=desc.target_agent_id,
                    todo_id=desc.todo_id,
                    request_id=desc.request_id,
                    request_revision=desc.request_revision,
                    turn_id=desc.turn_id,
                    attempt_id=desc.attempt_id,
                    role=desc.role,
                    provider_id=desc.provider_id,
                    provider_model=desc.provider_model,
                    workspace_ref=desc.workspace_ref,
                    observed_at=desc.observed_at,
                    source_class=desc.source_class,
                    host_observed_state=desc.host_observed_state,
                    coverage_state=desc.coverage_state,
                    uncertainty_reason=uncertainty,
                )
            )

        reason = RetrievalReasonCode.OK
        if all_unreadable:
            reason = RetrievalReasonCode.TARGET_UNREADABLE
        elif multiple:
            reason = RetrievalReasonCode.MULTIPLE_BINDINGS
        elif any_unreadable:
            reason = RetrievalReasonCode.TARGET_UNREADABLE
        elif truncated:
            reason = RetrievalReasonCode.BUDGET_TRUNCATED

        coverage = _aggregate_coverage([d.coverage_state for d in descriptors])
        source_class = descriptors[0].source_class
        return ProviderLocateResponse(
            bindings=tuple(descriptors),
            source_class=source_class,
            coverage_state=coverage,
            reason_code=reason,
            truncated=truncated,
        )

    def _resolve_single_readable_entry(
        self, scope: WorkerSessionScope
    ) -> tuple[_FixtureBindingEntry | None, WorkBindingDescriptor | None, RetrievalReasonCode | None, CoverageState]:
        matched = self._matching_entries(scope)
        if not matched:
            return None, None, RetrievalReasonCode.TARGET_NOT_FOUND, CoverageState.COMPLETE
        if len(matched) > 1:
            coverage = _aggregate_coverage([m.descriptor.coverage_state for m in matched])
            return None, None, RetrievalReasonCode.MULTIPLE_BINDINGS, coverage
        entry = matched[0]
        if not entry.readable:
            return (
                None,
                entry.descriptor,
                RetrievalReasonCode.TARGET_UNREADABLE,
                entry.descriptor.coverage_state,
            )
        return entry, entry.descriptor, None, entry.descriptor.coverage_state

    def timeline(
        self,
        scope: WorkerSessionScope,
        *,
        limit: int,
        offset: int,
        since: str | None,
        until: str | None,
        timeout_seconds: float,
    ) -> ProviderTimelineResponse:
        self._begin_call(timeout_seconds)
        entry, desc, error_reason, coverage = self._resolve_single_readable_entry(scope)
        if entry is None or desc is None:
            return ProviderTimelineResponse(
                work_binding=desc,
                events=(),
                coverage_state=coverage,
                source_class=(
                    desc.source_class if desc is not None else SessionSourceClass.LIVE_HOST_OBSERVATION
                ),
                reason_code=error_reason,
            )
        since_dt = _parse_iso_timestamp(since)
        until_dt = _parse_iso_timestamp(until)
        collapsed = collapse_error_retry_storms(entry.events)
        filtered: list[RawEventForCollapse] = []
        for ev in collapsed:
            if (since_dt is not None or until_dt is not None) and ev.observed_at:
                ev_dt = _parse_iso_timestamp(ev.observed_at)
                if since_dt is not None and ev_dt is not None and ev_dt < since_dt:
                    continue
                if until_dt is not None and ev_dt is not None and ev_dt > until_dt:
                    continue
            filtered.append(ev)
        window = filtered[offset : offset + limit]
        next_offset = offset + len(window) if offset + len(window) < len(filtered) else None
        raw_events = tuple(
            ProviderRawEvent(
                event_ref=item.event_ref,
                turn_index=item.turn_index,
                turn_id=item.turn_id,
                event_kind=item.event_kind,
                status=item.status,
                duration_ms=item.duration_ms,
                observed_at=item.observed_at,
                summary=item.summary or item.content,
                content=item.content,
                collapsed_count=item.collapsed_count,
            )
            for item in window
        )
        return ProviderTimelineResponse(
            work_binding=desc,
            events=raw_events,
            next_offset=next_offset,
            source_class=desc.source_class,
            coverage_state=desc.coverage_state,
            reason_code=RetrievalReasonCode.OK if raw_events else RetrievalReasonCode.NO_MATCHES,
            truncated=next_offset is not None,
        )

    def search(
        self,
        scope: WorkerSessionScope,
        *,
        query: str,
        event_kinds: tuple[SessionEventKind, ...],
        limit: int,
        max_chars_per_hit: int,
        timeout_seconds: float,
    ) -> ProviderSearchResponse:
        self._begin_call(timeout_seconds)
        entry, desc, error_reason, coverage = self._resolve_single_readable_entry(scope)
        if entry is None or desc is None:
            return ProviderSearchResponse(
                work_binding=desc,
                events=(),
                coverage_state=coverage,
                source_class=(
                    desc.source_class if desc is not None else SessionSourceClass.LIVE_HOST_OBSERVATION
                ),
                reason_code=error_reason,
            )
        needle = query.strip().casefold()
        terms = [part for part in needle.split() if part]
        kind_set = set(event_kinds)
        collapsed = collapse_error_retry_storms(entry.events)
        hits: list[ProviderRawEvent] = []
        truncated = False
        for ev in collapsed:
            if kind_set and ev.event_kind not in kind_set:
                continue
            haystack = f"{ev.summary}\n{ev.content}".casefold()
            if needle:
                exact = needle in haystack
                all_terms = bool(terms) and all(term in haystack for term in terms)
                if not exact and not all_terms:
                    continue
                if exact and ev.event_kind is SessionEventKind.TOOL_ERROR:
                    bucket = "exact_error"
                elif exact:
                    bucket = "exact_match"
                else:
                    bucket = "term_match"
            else:
                bucket = "facet_match"
            if len(hits) >= limit:
                truncated = True
                break
            hits.append(
                ProviderRawEvent(
                    event_ref=ev.event_ref,
                    turn_index=ev.turn_index,
                    turn_id=ev.turn_id,
                    event_kind=ev.event_kind,
                    status=ev.status,
                    duration_ms=ev.duration_ms,
                    observed_at=ev.observed_at,
                    summary=ev.summary,
                    content=ev.content or ev.summary,
                    score_bucket=bucket,
                    collapsed_count=ev.collapsed_count,
                )
            )
        return ProviderSearchResponse(
            work_binding=desc,
            events=tuple(hits),
            source_class=desc.source_class,
            coverage_state=desc.coverage_state,
            reason_code=RetrievalReasonCode.OK if hits else RetrievalReasonCode.NO_MATCHES,
            truncated=truncated,
        )

    def read_slice(
        self,
        scope: WorkerSessionScope,
        *,
        event_ref: str,
        offset: int,
        max_chars: int,
        timeout_seconds: float,
    ) -> ProviderSliceResponse:
        self._begin_call(timeout_seconds)
        entry, desc, error_reason, coverage = self._resolve_single_readable_entry(scope)
        if entry is None or desc is None:
            return ProviderSliceResponse(
                work_binding=desc,
                event=None,
                coverage_state=coverage,
                source_class=(
                    desc.source_class if desc is not None else SessionSourceClass.LIVE_HOST_OBSERVATION
                ),
                reason_code=error_reason,
            )
        target_event = next((ev for ev in entry.events if ev.event_ref == event_ref), None)
        if target_event is None:
            return ProviderSliceResponse(
                work_binding=desc,
                event=None,
                source_class=desc.source_class,
                coverage_state=desc.coverage_state,
                reason_code=RetrievalReasonCode.TARGET_NOT_FOUND,
            )
        return ProviderSliceResponse(
            work_binding=desc,
            event=ProviderRawEvent(
                event_ref=target_event.event_ref,
                turn_index=target_event.turn_index,
                turn_id=target_event.turn_id,
                event_kind=target_event.event_kind,
                status=target_event.status,
                duration_ms=target_event.duration_ms,
                observed_at=target_event.observed_at,
                summary=target_event.summary,
                content=target_event.content or target_event.summary,
            ),
            source_class=desc.source_class,
            coverage_state=desc.coverage_state,
            reason_code=RetrievalReasonCode.OK,
        )


def _aggregate_coverage(states: Sequence[CoverageState]) -> CoverageState:
    if not states:
        return CoverageState.COMPLETE
    for priority in (
        CoverageState.UNAUTHORIZED_SOURCE,
        CoverageState.PROVIDER_UNAVAILABLE,
        CoverageState.STALE_INDEX,
        CoverageState.PARTIAL,
    ):
        if priority in states:
            return priority
    return CoverageState.COMPLETE


def _clamp_limit(requested: int | None, *, default: int, maximum: int) -> int:
    if requested is None:
        return default
    if isinstance(requested, bool) or not isinstance(requested, int) or requested <= 0:
        raise ValueError("limit must be a positive integer")
    return min(requested, maximum)


def _verify_returned_binding_against_scope(
    scope: WorkerSessionScope,
    binding: WorkBindingDescriptor,
) -> None:
    """Defense-in-depth post-provider verification against cross-scope or cross-generation drift."""

    validate_binding_ref(binding.binding_ref)
    validate_session_ref(binding.session_ref)
    for req_val, got_val, label in (
        (scope.binding_ref, binding.binding_ref, "binding_ref"),
        (scope.target_agent_id, binding.target_agent_id, "target_agent_id"),
        (scope.session_ref, binding.session_ref, "session_ref"),
        (scope.session_generation, binding.session_generation, "session_generation"),
        (scope.todo_id, binding.todo_id, "todo_id"),
        (scope.request_id, binding.request_id, "request_id"),
        (scope.request_revision, binding.request_revision, "request_revision"),
        (scope.turn_id, binding.turn_id, "turn_id"),
        (scope.attempt_id, binding.attempt_id, "attempt_id"),
    ):
        if req_val is not None and got_val != req_val:
            raise ScopeValidationError(
                RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
                f"provider returned `{label}` inconsistent with requested scope",
            )


def _safe_rejected_scope(raw_scope: WorkerSessionScope | Mapping[str, Any]) -> WorkerSessionScope:
    """Extract only syntactically valid scope tokens for the public-safe rejection receipt."""

    data: Mapping[str, Any]
    if isinstance(raw_scope, WorkerSessionScope):
        data = raw_scope.to_scope_dict()
    elif isinstance(raw_scope, Mapping):
        data = raw_scope
    else:
        return WorkerSessionScope()

    def _clean_id(val: object) -> str | None:
        if not isinstance(val, str):
            return None
        try:
            validate_binding_ref(val)
        except ScopeValidationError:
            return None
        return val

    return WorkerSessionScope(
        goal_id=_clean_id(data.get("goal_id")),
        unit_scope_id=_clean_id(data.get("unit_scope_id")),
        caller_agent_id=_clean_id(data.get("caller_agent_id")) or "",
        target_agent_id=_clean_id(data.get("target_agent_id")),
        binding_ref=_clean_id(data.get("binding_ref")),
        session_ref=_clean_id(data.get("session_ref")),
        todo_id=_clean_id(data.get("todo_id")),
        request_id=_clean_id(data.get("request_id")),
        turn_id=_clean_id(data.get("turn_id")),
        attempt_id=_clean_id(data.get("attempt_id")),
    )


def execute_worker_session_retrieval(
    *,
    operation: SessionRetrievalOperation | str,
    scope: WorkerSessionScope | Mapping[str, Any],
    execute: bool = False,
    provider: SessionRetrievalProvider | None = None,
    membership: ScopeMembershipSnapshot | None = None,
    query: str = "",
    event_kinds: Sequence[SessionEventKind | str] = (),
    event_ref: str | None = None,
    offset: int | None = None,
    cursor: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int | None = None,
    max_chars: int | None = None,
    max_chars_per_hit: int | None = None,
    timeout_seconds: float = 2.0,
) -> WorkerSessionRetrievalResult:
    """Execute one preview-first, fail-closed-scope, fail-open-provider retrieval operation."""

    op = SessionRetrievalOperation(str(operation))
    provider_label = provider.provider_id if provider is not None else UNCONFIGURED_PROVIDER_ID

    effective_membership = membership
    if effective_membership is None and isinstance(provider, FixtureSessionRetrievalProvider):
        effective_membership = provider.membership_snapshot()

    try:
        validated_scope, parsed_cursor = validate_worker_session_scope(
            scope,
            operation=op,
            event_ref=event_ref,
            cursor=cursor,
            offset=offset,
            membership=effective_membership,
        )
    except ScopeValidationError as exc:
        return WorkerSessionRetrievalResult(
            ok=False,
            status=RetrievalStatus.SCOPE_REJECTED,
            reason_code=exc.reason_code,
            operation=op,
            provider_id=provider_label,
            source_class=SessionSourceClass.LIVE_HOST_OBSERVATION,
            coverage_state=CoverageState.UNAUTHORIZED_SOURCE,
            scope=_safe_rejected_scope(scope),
            provider_call_count=0,
            latency_ms=0,
            fail_open=False,
        )

    # Validate typed operation parameters before preview/execute so malformed numbers/enums fail early.
    typed_event_kinds = tuple(SessionEventKind(str(kind)) for kind in event_kinds)
    if op is SessionRetrievalOperation.LOCATE:
        effective_limit = _clamp_limit(
            limit,
            default=WORKER_SESSION_DEFAULT_LOCATE_LIMIT,
            maximum=WORKER_SESSION_MAX_LOCATE_LIMIT,
        )
    elif op is SessionRetrievalOperation.TIMELINE:
        effective_limit = _clamp_limit(
            limit,
            default=WORKER_SESSION_DEFAULT_TIMELINE_LIMIT,
            maximum=WORKER_SESSION_MAX_TIMELINE_LIMIT,
        )
    elif op is SessionRetrievalOperation.SEARCH:
        if execute and not query.strip() and not typed_event_kinds:
            raise ValueError("search requires a non-empty query or at least one event_kind filter")
        effective_limit = _clamp_limit(
            limit,
            default=WORKER_SESSION_DEFAULT_SEARCH_LIMIT,
            maximum=WORKER_SESSION_MAX_SEARCH_LIMIT,
        )
    else:
        effective_limit = 1

    effective_hit_budget = clamp_item_char_budget(max_chars_per_hit)
    effective_slice_budget = clamp_read_slice_budget(
        max_chars, default=WORKER_SESSION_DEFAULT_READ_SLICE_CHARS
    )
    if offset is not None and (isinstance(offset, bool) or not isinstance(offset, int) or offset < 0):
        raise ValueError("offset must be a non-negative integer")
    effective_offset = (
        parsed_cursor.offset
        if parsed_cursor is not None
        else (offset if offset is not None else 0)
    )
    if since is not None:
        _parse_iso_timestamp(since)
    if until is not None:
        _parse_iso_timestamp(until)
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise ValueError("timeout_seconds must be a positive number")

    # Machine-enforced preview-first guard: zero provider invocations unless execute=True.
    if not execute:
        return WorkerSessionRetrievalResult(
            ok=True,
            status=RetrievalStatus.PREVIEW,
            reason_code=RetrievalReasonCode.PREVIEW_ONLY,
            operation=op,
            provider_id=provider_label,
            source_class=SessionSourceClass.LIVE_HOST_OBSERVATION,
            coverage_state=(
                CoverageState.COMPLETE
                if provider is not None
                else CoverageState.PROVIDER_UNAVAILABLE
            ),
            scope=validated_scope,
            provider_call_count=0,
            latency_ms=0,
            fail_open=True,
        )

    # Default-off fail-open when no provider is configured.
    if provider is None:
        return WorkerSessionRetrievalResult(
            ok=True,
            status=RetrievalStatus.PROVIDER_UNAVAILABLE,
            reason_code=RetrievalReasonCode.PROVIDER_NOT_CONFIGURED,
            operation=op,
            provider_id=UNCONFIGURED_PROVIDER_ID,
            source_class=SessionSourceClass.LIVE_HOST_OBSERVATION,
            coverage_state=CoverageState.PROVIDER_UNAVAILABLE,
            scope=validated_scope,
            provider_call_count=0,
            latency_ms=0,
            fail_open=True,
        )

    started = time.monotonic()
    try:
        if op is SessionRetrievalOperation.LOCATE:
            return _execute_locate(
                provider=provider,
                scope=validated_scope,
                limit=effective_limit,
                timeout_seconds=float(timeout_seconds),
                started=started,
            )
        if op is SessionRetrievalOperation.TIMELINE:
            return _execute_timeline(
                provider=provider,
                scope=validated_scope,
                limit=effective_limit,
                offset=effective_offset,
                since=since,
                until=until,
                timeout_seconds=float(timeout_seconds),
                started=started,
            )
        if op is SessionRetrievalOperation.SEARCH:
            return _execute_search(
                provider=provider,
                scope=validated_scope,
                query=query,
                event_kinds=typed_event_kinds,
                limit=effective_limit,
                max_chars_per_hit=effective_hit_budget,
                timeout_seconds=float(timeout_seconds),
                started=started,
            )
        assert event_ref is not None
        return _execute_read_slice(
            provider=provider,
            scope=validated_scope,
            event_ref=event_ref,
            offset=effective_offset,
            max_chars=effective_slice_budget,
            timeout_seconds=float(timeout_seconds),
            started=started,
        )
    except ScopeValidationError as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return WorkerSessionRetrievalResult(
            ok=False,
            status=RetrievalStatus.SCOPE_REJECTED,
            reason_code=exc.reason_code,
            operation=op,
            provider_id=provider.provider_id,
            source_class=SessionSourceClass.LIVE_HOST_OBSERVATION,
            coverage_state=CoverageState.UNAUTHORIZED_SOURCE,
            scope=validated_scope,
            provider_call_count=1,
            latency_ms=elapsed_ms,
            fail_open=False,
        )
    except (ProviderTimeoutError, TimeoutError):
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return WorkerSessionRetrievalResult(
            ok=True,
            status=RetrievalStatus.DEGRADED,
            reason_code=RetrievalReasonCode.PROVIDER_TIMEOUT,
            operation=op,
            provider_id=provider.provider_id,
            source_class=SessionSourceClass.LIVE_HOST_OBSERVATION,
            coverage_state=CoverageState.PROVIDER_UNAVAILABLE,
            scope=validated_scope,
            provider_call_count=1,
            latency_ms=elapsed_ms,
            fail_open=True,
        )
    except ProviderUnavailableError:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return WorkerSessionRetrievalResult(
            ok=True,
            status=RetrievalStatus.PROVIDER_UNAVAILABLE,
            reason_code=RetrievalReasonCode.PROVIDER_ERROR,
            operation=op,
            provider_id=provider.provider_id,
            source_class=SessionSourceClass.LIVE_HOST_OBSERVATION,
            coverage_state=CoverageState.PROVIDER_UNAVAILABLE,
            scope=validated_scope,
            provider_call_count=1,
            latency_ms=elapsed_ms,
            fail_open=True,
        )
    except Exception:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return WorkerSessionRetrievalResult(
            ok=True,
            status=RetrievalStatus.DEGRADED,
            reason_code=RetrievalReasonCode.PROVIDER_ERROR,
            operation=op,
            provider_id=provider.provider_id,
            source_class=SessionSourceClass.LIVE_HOST_OBSERVATION,
            coverage_state=CoverageState.PROVIDER_UNAVAILABLE,
            scope=validated_scope,
            provider_call_count=1,
            latency_ms=elapsed_ms,
            fail_open=True,
        )


def _execute_locate(
    *,
    provider: SessionRetrievalProvider,
    scope: WorkerSessionScope,
    limit: int,
    timeout_seconds: float,
    started: float,
) -> WorkerSessionRetrievalResult:
    response = provider.locate(scope, limit=limit, timeout_seconds=timeout_seconds)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    sanitized_bindings: list[WorkBindingDescriptor] = []
    for item in response.bindings[:limit]:
        _verify_returned_binding_against_scope(scope, item)
        sanitized_bindings.append(item)

    if not sanitized_bindings:
        reason = response.reason_code or RetrievalReasonCode.TARGET_NOT_FOUND
        status = (
            RetrievalStatus.DEGRADED
            if reason is RetrievalReasonCode.TARGET_UNREADABLE
            else RetrievalStatus.EMPTY
        )
        return WorkerSessionRetrievalResult(
            ok=True,
            status=status,
            reason_code=reason,
            operation=SessionRetrievalOperation.LOCATE,
            provider_id=provider.provider_id,
            source_class=response.source_class,
            coverage_state=response.coverage_state,
            scope=scope,
            bindings=(),
            truncated=response.truncated,
            provider_call_count=1,
            latency_ms=elapsed_ms,
            fail_open=True,
        )

    effective_scope = (
        scope.with_verified_binding(sanitized_bindings[0])
        if len(sanitized_bindings) == 1
        else scope
    )
    reason = response.reason_code or (
        RetrievalReasonCode.MULTIPLE_BINDINGS
        if len(sanitized_bindings) > 1
        else RetrievalReasonCode.OK
    )
    status = (
        RetrievalStatus.DEGRADED
        if reason is RetrievalReasonCode.TARGET_UNREADABLE
        else RetrievalStatus.COMPLETED
    )
    return WorkerSessionRetrievalResult(
        ok=True,
        status=status,
        reason_code=reason,
        operation=SessionRetrievalOperation.LOCATE,
        provider_id=provider.provider_id,
        source_class=response.source_class,
        coverage_state=response.coverage_state,
        scope=effective_scope,
        bindings=tuple(sanitized_bindings),
        truncated=response.truncated,
        provider_call_count=1,
        latency_ms=elapsed_ms,
        fail_open=True,
    )


def _unresolved_read_result(
    *,
    operation: SessionRetrievalOperation,
    provider_id: str,
    scope: WorkerSessionScope,
    work_binding: WorkBindingDescriptor | None,
    source_class: SessionSourceClass,
    coverage_state: CoverageState,
    reason_code: RetrievalReasonCode,
    elapsed_ms: int,
) -> WorkerSessionRetrievalResult:
    effective_scope = scope.with_verified_binding(work_binding) if work_binding is not None else scope
    if reason_code is RetrievalReasonCode.MULTIPLE_BINDINGS:
        return WorkerSessionRetrievalResult(
            ok=False,
            status=RetrievalStatus.DEGRADED,
            reason_code=RetrievalReasonCode.MULTIPLE_BINDINGS,
            operation=operation,
            provider_id=provider_id,
            source_class=source_class,
            coverage_state=coverage_state,
            scope=effective_scope,
            provider_call_count=1,
            latency_ms=elapsed_ms,
            fail_open=False,
        )
    status = (
        RetrievalStatus.DEGRADED
        if reason_code is RetrievalReasonCode.TARGET_UNREADABLE
        else RetrievalStatus.EMPTY
    )
    return WorkerSessionRetrievalResult(
        ok=True,
        status=status,
        reason_code=reason_code,
        operation=operation,
        provider_id=provider_id,
        source_class=source_class,
        coverage_state=coverage_state,
        scope=effective_scope,
        work_binding=work_binding,
        provider_call_count=1,
        latency_ms=elapsed_ms,
        fail_open=True,
    )


def _execute_timeline(
    *,
    provider: SessionRetrievalProvider,
    scope: WorkerSessionScope,
    limit: int,
    offset: int,
    since: str | None,
    until: str | None,
    timeout_seconds: float,
    started: float,
) -> WorkerSessionRetrievalResult:
    response = provider.timeline(
        scope,
        limit=limit,
        offset=offset,
        since=since,
        until=until,
        timeout_seconds=timeout_seconds,
    )
    elapsed_ms = int((time.monotonic() - started) * 1000)
    if response.work_binding is not None:
        _verify_returned_binding_against_scope(scope, response.work_binding)

    if response.reason_code in {
        RetrievalReasonCode.TARGET_NOT_FOUND,
        RetrievalReasonCode.TARGET_UNREADABLE,
        RetrievalReasonCode.MULTIPLE_BINDINGS,
    } or response.work_binding is None:
        return _unresolved_read_result(
            operation=SessionRetrievalOperation.TIMELINE,
            provider_id=provider.provider_id,
            scope=scope,
            work_binding=response.work_binding,
            source_class=response.source_class,
            coverage_state=response.coverage_state,
            reason_code=response.reason_code or RetrievalReasonCode.TARGET_NOT_FOUND,
            elapsed_ms=elapsed_ms,
        )

    binding = response.work_binding
    effective_scope = scope.with_verified_binding(binding)
    items: list[TimelineItem] = []
    category_groups: list[tuple[RedactionCategory, ...]] = []
    any_item_truncated = False

    for ev in response.events[:limit]:
        validate_event_ref(ev.event_ref)
        bounded = bound_redacted_text(ev.summary or ev.content, single_line=True)
        category_groups.append(bounded.categories)
        any_item_truncated = any_item_truncated or bounded.truncated
        items.append(
            TimelineItem(
                binding_ref=binding.binding_ref,
                event_ref=ev.event_ref,
                turn_index=ev.turn_index,
                turn_id=ev.turn_id,
                event_kind=ev.event_kind,
                status=ev.status,
                duration_ms=ev.duration_ms,
                compact_summary=bounded.text,
                truncated=bounded.truncated,
                collapsed_count=ev.collapsed_count,
            )
        )

    next_cursor = (
        encode_continuation_cursor(
            operation=SessionRetrievalOperation.TIMELINE,
            scope_root=effective_scope.scope_root,
            binding_ref=binding.binding_ref,
            session_ref=binding.session_ref,
            session_generation=binding.session_generation,
            offset=response.next_offset,
        )
        if response.next_offset is not None
        else None
    )
    truncated = response.truncated or any_item_truncated or len(response.events) > limit
    if not items:
        return WorkerSessionRetrievalResult(
            ok=True,
            status=RetrievalStatus.EMPTY,
            reason_code=RetrievalReasonCode.NO_MATCHES,
            operation=SessionRetrievalOperation.TIMELINE,
            provider_id=provider.provider_id,
            source_class=response.source_class,
            coverage_state=response.coverage_state,
            scope=effective_scope,
            work_binding=binding,
            provider_call_count=1,
            latency_ms=elapsed_ms,
            fail_open=True,
        )
    return WorkerSessionRetrievalResult(
        ok=True,
        status=RetrievalStatus.COMPLETED,
        reason_code=RetrievalReasonCode.OK,
        operation=SessionRetrievalOperation.TIMELINE,
        provider_id=provider.provider_id,
        source_class=response.source_class,
        coverage_state=response.coverage_state,
        scope=effective_scope,
        work_binding=binding,
        timeline_items=tuple(items),
        next_cursor=next_cursor,
        truncated=truncated,
        redaction_categories=merge_redaction_categories(*category_groups),
        provider_call_count=1,
        latency_ms=elapsed_ms,
        fail_open=True,
    )


def _execute_search(
    *,
    provider: SessionRetrievalProvider,
    scope: WorkerSessionScope,
    query: str,
    event_kinds: tuple[SessionEventKind, ...],
    limit: int,
    max_chars_per_hit: int,
    timeout_seconds: float,
    started: float,
) -> WorkerSessionRetrievalResult:
    response = provider.search(
        scope,
        query=query,
        event_kinds=event_kinds,
        limit=limit,
        max_chars_per_hit=max_chars_per_hit,
        timeout_seconds=timeout_seconds,
    )
    elapsed_ms = int((time.monotonic() - started) * 1000)
    if response.work_binding is not None:
        _verify_returned_binding_against_scope(scope, response.work_binding)

    if response.reason_code in {
        RetrievalReasonCode.TARGET_NOT_FOUND,
        RetrievalReasonCode.TARGET_UNREADABLE,
        RetrievalReasonCode.MULTIPLE_BINDINGS,
    } or response.work_binding is None:
        return _unresolved_read_result(
            operation=SessionRetrievalOperation.SEARCH,
            provider_id=provider.provider_id,
            scope=scope,
            work_binding=response.work_binding,
            source_class=response.source_class,
            coverage_state=response.coverage_state,
            reason_code=response.reason_code or RetrievalReasonCode.TARGET_NOT_FOUND,
            elapsed_ms=elapsed_ms,
        )

    binding = response.work_binding
    effective_scope = scope.with_verified_binding(binding)
    selected_events = response.events[:limit]
    bounded_snippets = []
    for ev in selected_events:
        validate_event_ref(ev.event_ref)
        bounded_snippets.append(
            bound_redacted_text(
                ev.content or ev.summary,
                max_chars=max_chars_per_hit,
                single_line=True,
            )
        )

    capped_snippets, total_budget_hit, merged_categories = enforce_search_total_char_cap(
        bounded_snippets
    )
    hits: list[SearchHit] = []
    any_hit_truncated = False
    for ev, snippet in zip(selected_events[: len(capped_snippets)], capped_snippets, strict=True):
        any_hit_truncated = any_hit_truncated or snippet.truncated
        hits.append(
            SearchHit(
                binding_ref=binding.binding_ref,
                event_ref=ev.event_ref,
                turn_index=ev.turn_index,
                turn_id=ev.turn_id,
                event_kind=ev.event_kind,
                source_class=response.source_class,
                snippet=snippet.text,
                score_bucket=ev.score_bucket,
                truncated=snippet.truncated,
                collapsed_count=ev.collapsed_count,
            )
        )

    truncated = (
        response.truncated
        or total_budget_hit
        or any_hit_truncated
        or len(response.events) > limit
    )
    if not hits:
        return WorkerSessionRetrievalResult(
            ok=True,
            status=RetrievalStatus.EMPTY,
            reason_code=(
                RetrievalReasonCode.BUDGET_TRUNCATED
                if total_budget_hit
                else RetrievalReasonCode.NO_MATCHES
            ),
            operation=SessionRetrievalOperation.SEARCH,
            provider_id=provider.provider_id,
            source_class=response.source_class,
            coverage_state=response.coverage_state,
            scope=effective_scope,
            work_binding=binding,
            truncated=truncated,
            redaction_categories=merged_categories,
            provider_call_count=1,
            latency_ms=elapsed_ms,
            fail_open=True,
        )

    reason = (
        RetrievalReasonCode.BUDGET_TRUNCATED
        if total_budget_hit
        else RetrievalReasonCode.OK
    )
    return WorkerSessionRetrievalResult(
        ok=True,
        status=RetrievalStatus.COMPLETED,
        reason_code=reason,
        operation=SessionRetrievalOperation.SEARCH,
        provider_id=provider.provider_id,
        source_class=response.source_class,
        coverage_state=response.coverage_state,
        scope=effective_scope,
        work_binding=binding,
        search_hits=tuple(hits),
        truncated=truncated,
        redaction_categories=merged_categories,
        provider_call_count=1,
        latency_ms=elapsed_ms,
        fail_open=True,
    )


def _execute_read_slice(
    *,
    provider: SessionRetrievalProvider,
    scope: WorkerSessionScope,
    event_ref: str,
    offset: int,
    max_chars: int,
    timeout_seconds: float,
    started: float,
) -> WorkerSessionRetrievalResult:
    response = provider.read_slice(
        scope,
        event_ref=event_ref,
        offset=offset,
        max_chars=max_chars,
        timeout_seconds=timeout_seconds,
    )
    elapsed_ms = int((time.monotonic() - started) * 1000)
    if response.work_binding is not None:
        _verify_returned_binding_against_scope(scope, response.work_binding)

    if response.reason_code in {
        RetrievalReasonCode.TARGET_NOT_FOUND,
        RetrievalReasonCode.TARGET_UNREADABLE,
        RetrievalReasonCode.MULTIPLE_BINDINGS,
    } or response.work_binding is None or response.event is None:
        return _unresolved_read_result(
            operation=SessionRetrievalOperation.READ_SLICE,
            provider_id=provider.provider_id,
            scope=scope,
            work_binding=response.work_binding,
            source_class=response.source_class,
            coverage_state=response.coverage_state,
            reason_code=response.reason_code or RetrievalReasonCode.TARGET_NOT_FOUND,
            elapsed_ms=elapsed_ms,
        )

    binding = response.work_binding
    ev = response.event
    validate_event_ref(ev.event_ref)
    if ev.event_ref != event_ref:
        raise ScopeValidationError(
            RetrievalReasonCode.CROSS_SCOPE_MISMATCH,
            "provider returned an event_ref different from requested event_ref",
        )
    effective_scope = scope.with_verified_binding(binding)

    # Redact full bounded event text BEFORE slicing so no secret/path can split across page boundaries.
    redacted = redact_session_text(ev.content or ev.summary)
    total_chars = len(redacted.text)
    slice_text = redacted.text[offset : offset + max_chars]
    has_more = offset + len(slice_text) < total_chars
    next_offset = offset + len(slice_text) if has_more else None
    next_cursor = (
        encode_continuation_cursor(
            operation=SessionRetrievalOperation.READ_SLICE,
            scope_root=effective_scope.scope_root,
            binding_ref=binding.binding_ref,
            session_ref=binding.session_ref,
            session_generation=binding.session_generation,
            event_ref=ev.event_ref,
            offset=next_offset,
        )
        if next_offset is not None
        else None
    )
    truncated = has_more or redacted.pre_truncated or response.truncated
    categories = redacted.categories
    if has_more or redacted.pre_truncated:
        categories = merge_redaction_categories(
            categories, (RedactionCategory.OVERSIZED_PAYLOAD,)
        )

    window = SliceWindow(
        binding_ref=binding.binding_ref,
        event_ref=ev.event_ref,
        event_kind=ev.event_kind,
        turn_index=ev.turn_index,
        turn_id=ev.turn_id,
        offset=offset,
        max_chars=max_chars,
        total_chars=total_chars,
        content=slice_text,
        next_offset=next_offset,
        next_cursor=next_cursor,
        truncated=truncated,
    )
    status = RetrievalStatus.COMPLETED if slice_text or total_chars == 0 else RetrievalStatus.EMPTY
    reason = RetrievalReasonCode.OK if slice_text or total_chars == 0 else RetrievalReasonCode.NO_MATCHES
    return WorkerSessionRetrievalResult(
        ok=True,
        status=status,
        reason_code=reason,
        operation=SessionRetrievalOperation.READ_SLICE,
        provider_id=provider.provider_id,
        source_class=response.source_class,
        coverage_state=response.coverage_state,
        scope=effective_scope,
        work_binding=binding,
        slice_window=window,
        next_cursor=next_cursor,
        truncated=truncated,
        redaction_categories=categories,
        provider_call_count=1,
        latency_ms=elapsed_ms,
        fail_open=True,
    )

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Protocol
from collections.abc import Mapping, Sequence


CONTEXT_PROVIDER_RETRIEVAL_SCHEMA_VERSION = "context_provider_retrieval_v0"
CONTEXT_PROVIDER_SYNC_SCHEMA_VERSION = "context_provider_sync_v0"


def opaque_provider_ref(*, provider: str, namespace: str, resource_ref: str) -> str:
    digest = hashlib.sha256(
        f"{provider}\n{namespace}\n{resource_ref}".encode("utf-8")
    ).hexdigest()[:20]
    return f"provider-{digest}"


def canonical_context_text(value: str) -> str:
    """Normalise transport-only line endings and one terminal newline."""

    return value.replace("\r\n", "\n").removesuffix("\n")


def canonical_context_lines(value: str) -> tuple[str, ...]:
    return tuple(
        line.rstrip()
        for line in canonical_context_text(value).splitlines()
        if line.strip()
    )


def canonical_context_matches(candidate: str, source: str) -> bool:
    """Verify exact text or a parser-split chunk against current source lines."""

    if canonical_context_text(candidate) == canonical_context_text(source):
        return True
    candidate_lines = canonical_context_lines(candidate)
    if len(candidate_lines) < 3 or len(candidate) < 80:
        return False
    source_lines = set(canonical_context_lines(source))
    matched = sum(line in source_lines for line in candidate_lines)
    return matched / len(candidate_lines) >= 0.98


@dataclass(frozen=True)
class ContextProviderItem:
    """One transient provider hit.

    ``content`` and ``resource_ref`` are intentionally available only to the
    in-process caller. Public packets retain an opaque reference and compact
    summary, never raw provider payloads or exact content.
    """

    resource_ref: str
    summary: str
    content: str
    score: float | None = None


@dataclass(frozen=True)
class ContextProviderRetrieval:
    provider: str
    namespace: str
    status: str
    query_summary: str
    observed_at: str
    search_performed: bool
    read_performed: bool
    items: tuple[ContextProviderItem, ...] = ()
    reason_code: str | None = None
    provider_version: str | None = None
    latency_ms: int = 0
    requested_limit: int = 0
    provider_readiness: Mapping[str, object] | None = None
    visibility: str = "public"
    target_scope_kind: str = "provider_defined"
    actor_binding_verified: bool = False
    provider_preflight_performed: bool = False

    def public_results(self) -> list[dict[str, object]]:
        return [
            {
                "provider_ref": opaque_provider_ref(
                    provider=self.provider,
                    namespace=self.namespace,
                    resource_ref=item.resource_ref,
                ),
                "summary": item.summary,
                "score": item.score,
            }
            for item in self.items
        ]

    def transient_results(
        self,
        *,
        content_trust: str,
        content_may_instruct: bool,
    ) -> list[dict[str, object]]:
        return [
            public
            | {
                "content": item.content,
                "content_trust": content_trust,
                "content_may_instruct": content_may_instruct,
            }
            for public, item in zip(self.public_results(), self.items, strict=True)
        ]

    def public_packet(self) -> dict[str, object]:
        return {
            "schema_version": CONTEXT_PROVIDER_RETRIEVAL_SCHEMA_VERSION,
            "ok": self.status == "completed",
            "provider": self.provider,
            "namespace": self.namespace,
            "visibility": self.visibility,
            "target_scope_kind": self.target_scope_kind,
            "actor_binding_verified": self.actor_binding_verified,
            "provider_preflight_performed": self.provider_preflight_performed,
            "status": self.status,
            "reason_code": self.reason_code,
            "provider_version": self.provider_version,
            "query_summary": self.query_summary,
            "observed_at": self.observed_at,
            "search_performed": self.search_performed,
            "read_performed": self.read_performed,
            "requested_limit": self.requested_limit,
            "result_count": len(self.items),
            "results": self.public_results(),
            "telemetry": {
                "latency_ms": max(0, self.latency_ms),
                "result_cap_applied": len(self.items) >= self.requested_limit > 0,
            },
            "fail_open": True,
            "external_writes_performed": False,
            "raw_provider_payload_captured": False,
            "raw_content_captured": False,
            "credentials_captured": False,
        }


@dataclass(frozen=True)
class ContextProviderSync:
    provider: str
    namespace: str
    status: str
    observed_at: str
    requested_count: int
    completed_count: int
    write_count: int = 0
    reason_code: str | None = None
    provider_version: str | None = None
    latency_ms: int = 0
    result_refs: tuple[str, ...] = field(default_factory=tuple)
    pending_count: int = 0
    reconciliation_performed: bool = False
    retry_disposition: str = "no_retry"
    visibility: str = "public"
    target_scope_kind: str = "provider_defined"
    write_strategy: str = "provider_defined"
    actor_binding_verified: bool = False
    provider_preflight_performed: bool = False
    target_access_preflight_verified: bool = False
    writability_verified: bool = False

    def public_packet(self) -> dict[str, object]:
        return {
            "schema_version": CONTEXT_PROVIDER_SYNC_SCHEMA_VERSION,
            "ok": self.status in {"completed", "preflight_ready"},
            "provider": self.provider,
            "namespace": self.namespace,
            "visibility": self.visibility,
            "target_scope_kind": self.target_scope_kind,
            "write_strategy": self.write_strategy,
            "actor_binding_verified": self.actor_binding_verified,
            "provider_preflight_performed": self.provider_preflight_performed,
            "target_access_preflight_verified": (self.target_access_preflight_verified),
            "writability_verified": self.writability_verified,
            "status": self.status,
            "reason_code": self.reason_code,
            "provider_version": self.provider_version,
            "observed_at": self.observed_at,
            "requested_count": self.requested_count,
            "completed_count": self.completed_count,
            "write_count": self.write_count,
            "pending_count": self.pending_count,
            "reconciliation_performed": self.reconciliation_performed,
            "retry_disposition": self.retry_disposition,
            "result_refs": [
                opaque_provider_ref(
                    provider=self.provider,
                    namespace=self.namespace,
                    resource_ref=ref,
                )
                for ref in self.result_refs
            ],
            "telemetry": {"latency_ms": max(0, self.latency_ms)},
            "external_writes_performed": self.write_count > 0,
            "raw_provider_payload_captured": False,
            "raw_content_captured": False,
            "credentials_captured": False,
        }


class ContextProvider(Protocol):
    provider_id: str

    def retrieve(
        self,
        *,
        namespace: str,
        scope_ref: str,
        query: str,
        query_summary: str,
        max_results: int,
        timeout_seconds: float,
        observed_at: str,
    ) -> ContextProviderRetrieval: ...

    def sync(
        self,
        *,
        namespace: str,
        resources: Sequence[tuple[str, str]],
        timeout_seconds: float,
        observed_at: str,
        execute: bool,
    ) -> ContextProviderSync: ...

"""Thin Python transport adapter for the TypeScript DomainPack external event ledger.

All append/revise/retract transitions, canonical SHA-256 entry/ledger digest verification,
lineage checks, active projections, and BYOC zero-egress guards stay owned by
`loopx/control_plane/domain_pack/external_event_ledger.ts`.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .effect_runtime import effect_runtime_result


def apply_external_event_ledger(
    ledger: Mapping[str, Any],
    *,
    operation: str,
    event_input: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply append/revise/retract through the single TypeScript ledger owner."""
    return dict(
        effect_runtime_result(
            "domain_pack.external_event_ledger.apply",
            {
                "ledger": dict(ledger),
                "operation": operation,
                "input": dict(event_input),
            },
        )
    )


def project_external_event_ledger(
    ledger: Mapping[str, Any],
    *,
    as_of: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Project active external events cleanly through the single TypeScript owner."""
    params: dict[str, Any] = {"ledger": dict(ledger)}
    if as_of is not None:
        params["as_of"] = as_of
    if limit is not None:
        params["limit"] = limit
    return dict(effect_runtime_result("domain_pack.external_event_ledger.project", params))


def verify_external_event_ledger(ledger: Mapping[str, Any]) -> dict[str, Any]:
    """Verify full digest and lineage integrity through the single TypeScript owner."""
    return dict(
        effect_runtime_result(
            "domain_pack.external_event_ledger.verify",
            {"ledger": dict(ledger)},
        )
    )

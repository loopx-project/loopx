"""End-to-end tests for the Python external_event_ledger thin adapter over Effect Runtime."""
from __future__ import annotations

import hashlib
import json

import pytest

from loopx.control_plane.effect_runtime import restart_effect_runtime
from loopx.control_plane.external_event_ledger import (
    apply_external_event_ledger,
    project_external_event_ledger,
    verify_external_event_ledger,
)


@pytest.fixture(autouse=True)
def _cleanup_effect_runtime():
    yield
    restart_effect_runtime(wait_for_exit=True)


def _empty_ledger(*, domain_pack_id: str, zero_egress_required: bool) -> dict[str, object]:
    canonical = json.dumps(
        {
            "domain_pack_id": domain_pack_id,
            "entry_digests": [],
            "schema_version": "loopx_external_event_ledger_v0",
            "zero_egress_required": zero_egress_required,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return {
        "schema_version": "loopx_external_event_ledger_v0",
        "domain_pack_id": domain_pack_id,
        "zero_egress_required": zero_egress_required,
        "entries": [],
        "ledger_digest": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }


def test_external_event_ledger_adapter_roundtrip_and_zero_egress():
    ledger = _empty_ledger(domain_pack_id="byoc-pack", zero_egress_required=True)

    ledger = apply_external_event_ledger(
        ledger,
        operation="append",
        event_input={
            "event_id": "evt-1",
            "event_kind": "constraint_update",
            "effective_at": "2026-12-07T00:00:00Z",
            "recorded_at": "2026-12-07T00:01:00Z",
            "actor_kind": "owner",
            "actor_id": "owner-1",
            "summary": "Memory cap updated to 16 GiB",
            "payload": {"memory_gib": 16},
        },
    )
    ledger = apply_external_event_ledger(
        ledger,
        operation="revise",
        event_input={
            "target_event_id": "evt-1",
            "new_event_id": "evt-1-r2",
            "recorded_at": "2026-12-07T01:00:00Z",
            "actor_kind": "owner",
            "actor_id": "owner-1",
            "summary": "Memory cap tightened to 12 GiB",
            "payload": {"memory_gib": 12},
            "edit_reason": "Align with edge hardware profile",
        },
    )

    verified = verify_external_event_ledger(ledger)
    assert verified["ok"] is True
    assert verified["entry_count"] == 2

    projected = project_external_event_ledger(ledger, as_of="2026-12-07T02:00:00Z")
    assert projected["active_count"] == 1
    assert projected["superseded_count"] == 1
    assert projected["active_events"][0]["event_id"] == "evt-1-r2"

    ledger = apply_external_event_ledger(
        ledger,
        operation="retract",
        event_input={
            "target_event_id": "evt-1-r2",
            "retracted_at": "2026-12-07T03:00:00Z",
            "actor_kind": "owner",
            "actor_id": "owner-2",
            "retraction_reason": "Replaced by a local policy decision",
        },
    )
    assert ledger["entries"][1]["actor_id"] == "owner-1"
    assert ledger["entries"][1]["retraction_actor"] == {
        "actor_kind": "owner",
        "actor_id": "owner-2",
    }
    assert verify_external_event_ledger(ledger)["ok"] is True
    assert project_external_event_ledger(ledger)["retracted_count"] == 1

    with pytest.raises(Exception, match="Zero-egress DomainPack ledger rejects remote URLs"):
        apply_external_event_ledger(
            ledger,
            operation="append",
            event_input={
                "event_id": "evt-2",
                "event_kind": "signal",
                "effective_at": "2026-12-07T02:00:00Z",
                "recorded_at": "2026-12-07T02:00:00Z",
                "actor_kind": "imported_verified",
                "actor_id": "bot",
                "summary": "See https://example.com/leak",
            },
        )

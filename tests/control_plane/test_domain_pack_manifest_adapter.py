"""Tests for the thin Python adapter over loopx/control_plane/domain_pack/manifest.ts."""

from __future__ import annotations

from typing import Any

import pytest

from loopx.control_plane import domain_pack_manifest as adapter


def _sample_manifest(**overrides: Any) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "schema_version": "loopx_domain_pack_manifest_v0",
        "pack_id": "sample.byoc.pack",
        "pack_version": "0.1.0",
        "title": "Sample BYOC Domain Pack",
        "capabilities": [
            {
                "capability_id": "sample.operator.run",
                "kind": "operator",
                "entrypoint": "operators/run.ts",
                "side_effect": "read_only",
                "requires_network": False,
            }
        ],
        "verify_tree_pack": {
            "pack_id": "sample.verify_tree",
            "tiers": ["L0_core", "L2_private_deep"],
            "manifest_sha256": None,
            "pinned_revision": None,
            "optional_for_public_contributors": True,
        },
        "external_event_ledger": {
            "enabled": True,
            "schema_version": "loopx_external_event_ledger_v0",
            "editable_by_owner": True,
            "zero_egress_required": True,
        },
        "byoc_policy": {
            "zero_egress_required": True,
            "network_policy": "zero_egress",
            "allowed_hosts": [],
            "require_telemetry_suppressed": True,
        },
        "authority_policy": {
            "grants_goal_authority": False,
            "grants_merge_authority": False,
            "require_explicit_owner_gate_for_external_writes": True,
        },
    }
    manifest.update(overrides)
    return manifest


def test_validate_domain_pack_manifest_roundtrip() -> None:
    result = adapter.validate_domain_pack_manifest(_sample_manifest())
    assert result["ok"] is True
    assert result["violations"] == []
    assert len(result["manifest_digest"]) == 64
    assert result["manifest"]["manifest_digest"] == result["manifest_digest"]


def test_qualify_domain_pack_execution_wires_live_byoc_guard_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        adapter,
        "inspect_byoc_zero_egress",
        lambda: {
            "ready": True,
            "reason": "loopback_only",
            "telemetry_suppressed": True,
        },
    )
    receipt = adapter.qualify_domain_pack_execution(
        _sample_manifest(),
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        mounted_verify_tree_packs=[],
        available_capabilities=["sample.operator.run"],
    )
    assert receipt["schema_version"] == "loopx_domain_pack_qualification_v0"
    assert receipt["qualified"] is True
    assert receipt["zero_egress_enforced"] is True
    assert receipt["byoc_guard_ready"] is True
    assert receipt["verify_tree_status"] == "skipped_unmounted_public_contributor"


@pytest.mark.parametrize(
    ("observed", "qualified"),
    [
        (None, False),
        (["L2_private_deep"], False),
        (["L3_private_eval"], True),
        (["L3_held_out"], True),
        ([], False),
        ("L3_held_out", False),
    ],
)
def test_domain_pack_mount_tier_coverage(observed: object, qualified: bool) -> None:
    manifest = _sample_manifest()
    manifest["verify_tree_pack"]["tiers"] = ["L1_public", "L3_held_out"]
    receipt = adapter.qualify_domain_pack_execution(
        manifest,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard={"ready": True, "reason": "loopback_only", "telemetry_suppressed": True},
        mounted_verify_tree_packs=[
            {
                "pack_id": "sample.verify_tree",
                "status": "mounted_verified",
                **({"tiers": observed} if observed is not None else {}),
            }
        ],
    )
    assert receipt["qualified"] is qualified
    assert receipt["verify_tree_status"] == ("verified" if qualified else "failed")


def test_qualify_domain_pack_execution_fails_closed_when_os_guard_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        adapter,
        "inspect_byoc_zero_egress",
        lambda: {
            "ready": False,
            "reason": "linux_isolation_required",
            "telemetry_suppressed": True,
        },
    )
    receipt = adapter.qualify_domain_pack_execution(
        _sample_manifest(),
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
    )
    assert receipt["qualified"] is False
    assert receipt["byoc_guard_ready"] is False
    assert any(
        item["code"] == "byoc_zero_egress_guard_not_ready"
        and "linux_isolation_required" in item["message"]
        for item in receipt["violations"]
    )


def test_qualify_domain_pack_execution_blocks_private_local_path_leak() -> None:
    receipt = adapter.qualify_domain_pack_execution(
        _sample_manifest(),
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard={
            "ready": True,
            "reason": "loopback_only",
            "telemetry_suppressed": True,
        },
        mounted_verify_tree_packs=[
            {
                "pack_id": "sample.verify_tree",
                "status": "mounted_verified",
                "local_path": "/private/checkout",
            }
        ],
    )
    assert receipt["qualified"] is False
    assert any(
        item["code"] == "private_local_path_leaked" for item in receipt["violations"]
    )

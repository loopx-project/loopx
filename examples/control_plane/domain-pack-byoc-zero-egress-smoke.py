#!/usr/bin/env python3
"""Public-safe black-box smoke for DomainPackManifest + BYOC Zero-Egress qualification.

Exercises the TypeScript single owner (`loopx/control_plane/domain_pack/manifest.ts`)
through its thin Python transport adapter across:
1. Public-contributor degradation when an optional private VerifyTree pack is unmounted.
2. Strict pinned VerifyTree + LOOPX_BYOC_ZERO_EGRESS=1 pass.
3. Fail-closed rejections: authority escalation, external network policy, non-loopback host,
   and machine-private `local_path` leakage.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from loopx.capabilities.catalog import (  # noqa: E402
    domain_pack_capability_observations,
)
from loopx.control_plane.domain_pack_manifest import (  # noqa: E402
    qualify_domain_pack_execution,
    validate_domain_pack_manifest,
)


def _base_manifest() -> dict[str, object]:
    return {
        "schema_version": "loopx_domain_pack_manifest_v0",
        "pack_id": "smoke.domain.pack",
        "pack_version": "0.1.0",
        "title": "Smoke DomainPack Fixture",
        "capabilities": [
            {
                "capability_id": "smoke.operator.plan",
                "kind": "operator",
                "entrypoint": "operators/plan.ts",
                "side_effect": "read_only",
                "requires_network": False,
            }
        ],
        "verify_tree_pack": {
            "pack_id": "smoke.verify_tree",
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
            "network_policy": "loopback_only",
            "allowed_hosts": ["127.0.0.1"],
            "require_telemetry_suppressed": True,
        },
        "authority_policy": {
            "grants_goal_authority": False,
            "grants_merge_authority": False,
            "require_explicit_owner_gate_for_external_writes": True,
        },
    }


def main() -> int:
    ready_guard = {
        "ready": True,
        "reason": "loopback_only",
        "telemetry_suppressed": True,
    }

    validated = validate_domain_pack_manifest(_base_manifest())
    assert validated["ok"] is True, validated

    # 1. Public contributor without private VerifyTree mount degrades cleanly.
    public_receipt = qualify_domain_pack_execution(
        _base_manifest(),
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard=ready_guard,
        mounted_verify_tree_packs=[],
        available_capabilities=["smoke.operator.plan"],
    )
    assert public_receipt["qualified"] is True, public_receipt
    assert (
        public_receipt["verify_tree_status"] == "skipped_unmounted_public_contributor"
    )

    # 2. Pinned VerifyTree mount passes with matching digest and revision.
    pinned_sha = "1" * 64
    pinned_rev = "2" * 40
    pinned = _base_manifest()
    pinned["verify_tree_pack"] = {
        "pack_id": "smoke.verify_tree",
        "tiers": ["L2_private_deep"],
        "manifest_sha256": pinned_sha,
        "pinned_revision": pinned_rev,
        "optional_for_public_contributors": False,
    }
    pinned_receipt = qualify_domain_pack_execution(
        pinned,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard=ready_guard,
        mounted_verify_tree_packs=[
            {
                "pack_id": "smoke.verify_tree",
                "status": "mounted_verified",
                "manifest_sha256": pinned_sha,
                "pinned_revision": pinned_rev,
            }
        ],
    )
    assert pinned_receipt["qualified"] is True, pinned_receipt
    assert pinned_receipt["verify_tree_status"] == "verified"

    # 3. Fail-closed negative cases.
    escalated = _base_manifest()
    escalated["authority_policy"] = {
        "grants_goal_authority": True,
        "grants_merge_authority": False,
        "require_explicit_owner_gate_for_external_writes": True,
    }
    esc_receipt = qualify_domain_pack_execution(
        escalated, env={"LOOPX_BYOC_ZERO_EGRESS": "1"}, byoc_guard=ready_guard
    )
    assert esc_receipt["qualified"] is False
    assert any(
        v["code"] == "authority_escalation_forbidden"
        for v in esc_receipt["violations"]
    )

    egress = _base_manifest()
    egress["byoc_policy"] = {
        "zero_egress_required": True,
        "network_policy": "external",
        "allowed_hosts": ["api.example.invalid"],
        "require_telemetry_suppressed": True,
    }
    egress_receipt = qualify_domain_pack_execution(
        egress, env={"LOOPX_BYOC_ZERO_EGRESS": "1"}, byoc_guard=ready_guard
    )
    assert egress_receipt["qualified"] is False
    egress_codes = {v["code"] for v in egress_receipt["violations"]}
    assert "byoc_zero_egress_network_policy_violation" in egress_codes
    assert "byoc_zero_egress_non_loopback_host" in egress_codes

    leaked = qualify_domain_pack_execution(
        _base_manifest(),
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard=ready_guard,
        mounted_verify_tree_packs=[
            {
                "pack_id": "smoke.verify_tree",
                "status": "mounted_verified",
                "local_path": "/private/secret-path",
            }
        ],
    )
    assert leaked["qualified"] is False
    assert any(v["code"] == "private_local_path_leaked" for v in leaked["violations"])

    # 4. Self-hosted PostgreSQL external domain state projection + CLI tool registration.
    crd_manifest = _base_manifest()
    crd_manifest["domain_state_projection"] = {
        "storage_backend": "self_hosted_postgres",
        "namespace": "domain_pack.smoke_eval",
        "projection_mode": "digest_only",
        "core_schema_coupling": False,
        "zero_egress_required": True,
    }
    crd_manifest["cli_tools"] = [
        {
            "tool_id": "smoke.cli.plan",
            "command": "smoke-plan",
            "capability_id": "smoke.operator.plan",
            "extension_id": "loopx-domain-pack-reference",
            "input_schema_version": "loopx_domain_pack_reference_request_v0",
            "side_effect": "read_only",
            "requires_execute_flag": False,
        }
    ]
    crd_receipt = qualify_domain_pack_execution(
        crd_manifest,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard=ready_guard,
        mounted_verify_tree_packs=[],
        available_capabilities=["smoke.operator.plan"],
    )
    assert crd_receipt["qualified"] is True, crd_receipt

    bad_crd = _base_manifest()
    bad_crd["domain_state_projection"] = {
        "storage_backend": "self_hosted_postgres",
        "namespace": "postgresql://user:pass@127.0.0.1:5432/private",
        "projection_mode": "digest_only",
        "core_schema_coupling": True,
        "zero_egress_required": True,
    }
    bad_crd["cli_tools"] = [
        {
            "tool_id": "smoke.cli.shadow",
            "command": "quota",
            "capability_id": "smoke.operator.plan",
            "extension_id": None,
            "input_schema_version": "smoke_req_v0",
            "side_effect": "workspace_write",
            "requires_execute_flag": False,
        }
    ]
    bad_crd_receipt = qualify_domain_pack_execution(
        bad_crd, env={"LOOPX_BYOC_ZERO_EGRESS": "1"}, byoc_guard=ready_guard
    )
    assert bad_crd_receipt["qualified"] is False
    bad_crd_codes = {v["code"] for v in bad_crd_receipt["violations"]}
    assert "invalid_state_projection_namespace" in bad_crd_codes
    assert "core_schema_coupling_forbidden" in bad_crd_codes
    assert "cli_tool_reserved_command" in bad_crd_codes
    assert "cli_tool_side_effect_escalation" in bad_crd_codes

    # 5. Clean-room BYOC operator template CRD manifest validates and qualifies
    # against the live authoritative CapabilityRegistry under zero-egress.
    live_registered_caps = domain_pack_capability_observations()
    assert len(live_registered_caps) >= 20, len(live_registered_caps)
    clean_room_path = (
        ROOT / "examples" / "byoc-domain-operator-template" / "domain-pack.manifest.json"
    )
    clean_room_raw = json.loads(clean_room_path.read_text(encoding="utf-8"))
    clean_room_receipt = qualify_domain_pack_execution(
        clean_room_raw,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard=ready_guard,
        mounted_verify_tree_packs=[],
        available_capabilities=["example.allocation.operator.verify"],
        registered_capabilities=live_registered_caps,
    )
    assert clean_room_receipt["qualified"] is True, clean_room_receipt

    # 6. Classic LoopX built-in capability composition fails closed when registry
    # proof is missing, capability is unknown, or capability requires external network.
    missing_reg_receipt = qualify_domain_pack_execution(
        clean_room_raw,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard=ready_guard,
        mounted_verify_tree_packs=[],
        available_capabilities=["example.allocation.operator.verify"],
    )
    assert missing_reg_receipt["qualified"] is False
    assert any(
        v["code"] == "builtin_capability_registry_unavailable"
        for v in missing_reg_receipt["violations"]
    )

    bad_builtin = _base_manifest()
    bad_builtin["builtin_capabilities"] = [
        {"capability_id": "external-evidence-research", "required": True},
        {"capability_id": "nonexistent-builtin-cap", "required": True},
    ]
    bad_builtin_receipt = qualify_domain_pack_execution(
        bad_builtin,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard=ready_guard,
        mounted_verify_tree_packs=[],
        available_capabilities=["smoke.operator.plan"],
        registered_capabilities=live_registered_caps,
    )
    assert bad_builtin_receipt["qualified"] is False
    bad_builtin_codes = {v["code"] for v in bad_builtin_receipt["violations"]}
    assert "byoc_zero_egress_builtin_capability_requires_network" in bad_builtin_codes
    assert "missing_builtin_capability" in bad_builtin_codes

    print(
        json.dumps(
            {
                "ok": True,
                "manifest_digest": validated["manifest_digest"],
                "public_receipt_digest": public_receipt["receipt_digest"],
                "pinned_receipt_digest": pinned_receipt["receipt_digest"],
                "crd_receipt_digest": crd_receipt["receipt_digest"],
                "clean_room_receipt_digest": clean_room_receipt["receipt_digest"],
                "registered_capabilities_observed": len(live_registered_caps),
                "negative_cases_verified": 6,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

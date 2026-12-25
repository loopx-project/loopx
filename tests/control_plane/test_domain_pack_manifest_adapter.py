"""Tests for the thin Python adapter over loopx/control_plane/domain_pack/manifest.ts."""

from __future__ import annotations

import json
from pathlib import Path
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


def test_validate_and_qualify_crd_state_projection_and_cli_tools_parity() -> None:
    manifest = _sample_manifest(
        domain_state_projection={
            "storage_backend": "self_hosted_postgres",
            "namespace": "domain_pack.private_eval",
            "projection_mode": "digest_only",
            "core_schema_coupling": False,
            "zero_egress_required": True,
        },
        cli_tools=[
            {
                "tool_id": "sample.cli.run",
                "command": "sample-run",
                "capability_id": "sample.operator.run",
                "extension_id": "loopx-domain-pack-reference",
                "input_schema_version": "loopx_domain_pack_reference_request_v0",
                "side_effect": "read_only",
                "requires_execute_flag": False,
            }
        ],
    )
    validated = adapter.validate_domain_pack_manifest(manifest)
    assert validated["ok"] is True
    assert validated["manifest"]["domain_state_projection"]["storage_backend"] == (
        "self_hosted_postgres"
    )
    assert validated["manifest"]["cli_tools"][0]["command"] == "sample-run"

    rejected = adapter.validate_domain_pack_manifest(
        _sample_manifest(
            domain_state_projection={
                "storage_backend": "self_hosted_postgres",
                "namespace": "public",
                "projection_mode": "digest_only",
                "core_schema_coupling": True,
                "zero_egress_required": True,
            },
            cli_tools=[
                {
                    "tool_id": "sample.cli.shadow",
                    "command": "extension",
                    "capability_id": "sample.operator.run",
                    "extension_id": None,
                    "input_schema_version": "sample_v0",
                    "side_effect": "workspace_write",
                    "requires_execute_flag": False,
                }
            ],
        )
    )
    assert rejected["ok"] is False
    codes = {item["code"] for item in rejected["violations"]}
    assert "reserved_state_projection_namespace" in codes
    assert "core_schema_coupling_forbidden" in codes
    assert "cli_tool_reserved_command" in codes
    assert "cli_tool_side_effect_escalation" in codes
    assert "cli_tool_mutating_requires_execute_flag" in codes


def test_clean_room_byoc_operator_template_manifest_and_fail_closed_hardening() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    template_manifest_path = (
        repo_root / "examples" / "byoc-domain-operator-template" / "domain-pack.manifest.json"
    )
    raw_text = template_manifest_path.read_text(encoding="utf-8")
    assert "lark" not in raw_text.lower()
    raw = json.loads(raw_text)
    validated = adapter.validate_domain_pack_manifest(raw)
    assert validated["ok"] is True, validated
    for cap in validated["manifest"]["capabilities"]:
        assert (repo_root / cap["entrypoint"]).is_file(), cap["entrypoint"]

    receipt = adapter.qualify_domain_pack_execution(
        raw,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard={
            "ready": True,
            "reason": "loopback_only",
            "telemetry_suppressed": True,
        },
        mounted_verify_tree_packs=[],
        available_capabilities=["example.allocation.operator.verify"],
    )
    assert receipt["qualified"] is True, receipt

    # Rejects dotted reserved namespace, undeclared credential/path fields, and newer Core commands.
    hardened_reject = adapter.validate_domain_pack_manifest(
        _sample_manifest(
            domain_state_projection={
                "storage_backend": "self_hosted_postgres",
                "namespace": "public.private_eval",
                "projection_mode": "digest_only",
                "core_schema_coupling": False,
                "zero_egress_required": True,
                "dsn": "postgresql://user:secret@127.0.0.1:5432/db",
            },
            cli_tools=[
                {
                    "tool_id": "sample.cli.shadow_dp",
                    "command": "domain-pack",
                    "capability_id": "sample.operator.run",
                    "extension_id": None,
                    "input_schema_version": "sample_v0",
                    "side_effect": "read_only",
                    "requires_execute_flag": False,
                    "local_path": "/private/bin/tool",
                }
            ],
        )
    )
    assert hardened_reject["ok"] is False
    hardened_codes = {item["code"] for item in hardened_reject["violations"]}
    assert "reserved_state_projection_namespace" in hardened_codes
    assert "state_projection_forbidden_field" in hardened_codes
    assert "cli_tool_reserved_command" in hardened_codes
    assert "cli_tool_forbidden_field" in hardened_codes

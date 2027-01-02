"""Tests for the thin Python adapter over loopx/control_plane/domain_pack/manifest.ts."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest

from loopx import cli_runtime, help_surface
from loopx.capabilities.catalog import build_capability_registry, domain_pack_capability_observations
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
        registered_capabilities=domain_pack_capability_observations(),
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


@pytest.mark.parametrize(
    ("declaration", "zero_egress", "violation"),
    [
        ({}, True, "byoc_zero_egress_builtin_capability_network_unattested"),
        ({"requires_network": 0}, True, "byoc_zero_egress_builtin_capability_network_unattested"),
        ({"requires_network": "false"}, True, "byoc_zero_egress_builtin_capability_network_unattested"),
        ({"requires_network": True}, True, "byoc_zero_egress_builtin_capability_requires_network"),
        ({"requires_network": False}, True, None),
        ({}, False, None),
    ],
)
def test_registry_preserves_network_evidence_for_domain_pack_qualification(
    declaration: dict[str, object], zero_egress: bool, violation: str | None,
) -> None:
    registry = build_capability_registry()
    record = registry.get("change-quality-qualification")
    record.pop("requires_network", None)
    record["id"] = "sample-builtin"
    registry.register_capability(record | declaration)
    observations = domain_pack_capability_observations(registry)
    manifest = _sample_manifest(builtin_capabilities=[{"capability_id": "sample-builtin", "required": True}])
    # Isolate the environment switch from the manifest's own enforcement.
    manifest["byoc_policy"]["zero_egress_required"] = False
    manifest["external_event_ledger"]["zero_egress_required"] = False
    receipt = adapter.qualify_domain_pack_execution(
        manifest,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1" if zero_egress else "0"},
        byoc_guard={"ready": True, "reason": "loopback_only", "telemetry_suppressed": True},
        mounted_verify_tree_packs=[],
        available_capabilities=["sample.operator.run"],
        registered_capabilities=observations,
    )
    assert receipt["zero_egress_enforced"] is zero_egress
    assert receipt["qualified"] is (violation is None)
    assert [item["code"] for item in receipt["violations"]] == ([] if violation is None else [violation])


def test_builtin_capabilities_live_registry_qualification_and_zero_egress_enforcement() -> None:
    observations = domain_pack_capability_observations()
    assert len(observations) >= 20
    by_id = {obs["capability_id"]: obs for obs in observations}
    assert by_id["change-quality-qualification"]["requires_network"] is False
    assert by_id["external-evidence-research"]["requires_network"] is True
    assert all("local_path" not in obs for obs in observations)

    offline_manifest = _sample_manifest(
        builtin_capabilities=[
            {"capability_id": "issue-fix", "required": True},
            {"capability_id": "change-quality-qualification", "required": True},
            {"capability_id": "anti-entropy-governance", "required": True},
            {"capability_id": "public-safe-outbound", "required": True},
            {"capability_id": "explore", "required": True},
            {"capability_id": "benchmark-toolkit", "required": True},
            {"capability_id": "performance-diagnosis", "required": True},
            {"capability_id": "decision-context", "required": True},
            {"capability_id": "reward-memory", "required": True},
            {"capability_id": "reliability-diagnostics", "required": True},
        ]
    )
    ok_receipt = adapter.qualify_domain_pack_execution(
        offline_manifest,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard={
            "ready": True,
            "reason": "loopback_only",
            "telemetry_suppressed": True,
        },
        mounted_verify_tree_packs=[],
        available_capabilities=["sample.operator.run"],
        registered_capabilities=observations,
    )
    assert ok_receipt["qualified"] is True, ok_receipt

    net_manifest = _sample_manifest(
        builtin_capabilities=[
            {"capability_id": "external-evidence-research", "required": True},
            {"capability_id": "unknown-builtin-capability", "required": True},
        ]
    )
    blocked_receipt = adapter.qualify_domain_pack_execution(
        net_manifest,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard={
            "ready": True,
            "reason": "loopback_only",
            "telemetry_suppressed": True,
        },
        mounted_verify_tree_packs=[],
        available_capabilities=["sample.operator.run"],
        registered_capabilities=observations,
    )
    assert blocked_receipt["qualified"] is False
    codes = {v["code"] for v in blocked_receipt["violations"]}
    assert "byoc_zero_egress_builtin_capability_requires_network" in codes
    assert "missing_builtin_capability" in codes

    # Unattested requires_network must fail closed under BYOC zero-egress.
    unattested_obs = [
        {
            "capability_id": "change-quality-qualification",
            "origin": "builtin",
            "installed": True,
            "enabled": True,
            "ready": True,
        }
    ]
    unattested_receipt = adapter.qualify_domain_pack_execution(
        _sample_manifest(
            builtin_capabilities=[
                {"capability_id": "change-quality-qualification", "required": True},
            ]
        ),
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard={
            "ready": True,
            "reason": "loopback_only",
            "telemetry_suppressed": True,
        },
        mounted_verify_tree_packs=[],
        available_capabilities=["sample.operator.run"],
        registered_capabilities=unattested_obs,
    )
    assert unattested_receipt["qualified"] is False
    assert any(
        v["code"] == "byoc_zero_egress_builtin_capability_network_unattested"
        for v in unattested_receipt["violations"]
    )


def test_reserved_core_cli_commands_cover_live_core_cli_surface() -> None:
    import argparse
    from loopx.cli import build_parser

    cmd_re = re.compile(r"^[a-z][a-z0-9-]{1,63}$")
    core_commands: set[str] = set()
    parser = build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name in action.choices.keys():
                if isinstance(name, str) and cmd_re.fullmatch(name):
                    core_commands.add(name)
    for attr in (
        "_REGISTRY_OPTIONAL_COMMANDS",
        "_STATUS_COMMANDS",
        "PROJECT_LIFECYCLE_COMMANDS",
        "_REGISTRY_INSPECTION_COMMANDS",
        "_SELECTED_COMMANDS",
        "_WORKSPACE_COMMANDS",
        "_CORE_UPDATE_COMMANDS",
        "_CORE_BACKUP_COMMANDS",
    ):
        values = getattr(cli_runtime, attr, ())
        for value in values:
            if isinstance(value, str) and cmd_re.fullmatch(value):
                core_commands.add(value)
    for group in help_surface.COMMAND_GROUPS:
        items = group["commands"]
        assert isinstance(items, list)
        for item in items:
            raw = (
                item.get("name") or item.get("command")
                if isinstance(item, dict)
                else (item[0] if isinstance(item, (list, tuple)) else item)
            )
            if not isinstance(raw, str):
                continue
            for part in raw.split("/"):
                part = part.strip()
                if part.startswith("loopx "):
                    token = part[6:].strip().split()[0]
                    if cmd_re.fullmatch(token):
                        core_commands.add(token)
                elif cmd_re.fullmatch(part):
                    core_commands.add(part)

    assert len(core_commands) >= 90
    sorted_cmds = sorted(core_commands)
    # Validate in batches of 32 (MAX_CLI_TOOLS) to confirm every Core CLI command is reserved.
    for start in range(0, len(sorted_cmds), 32):
        batch = sorted_cmds[start : start + 32]
        result = adapter.validate_domain_pack_manifest(
            _sample_manifest(
                cli_tools=[
                    {
                        "tool_id": f"probe.cli.{idx}",
                        "command": cmd,
                        "capability_id": "sample.operator.run",
                        "extension_id": None,
                        "input_schema_version": "probe_v0",
                        "side_effect": "read_only",
                        "requires_execute_flag": False,
                    }
                    for idx, cmd in enumerate(batch)
                ]
            )
        )
        assert result["ok"] is False
        rejected_fields = {
            v["field"]
            for v in result["violations"]
            if v["code"] == "cli_tool_reserved_command"
        }
        missing = [
            cmd
            for idx, cmd in enumerate(batch)
            if f"cli_tools[{idx}].command" not in rejected_fields
        ]
        assert not missing, f"Core CLI commands not reserved in manifest.ts: {missing}"


def test_adapter_routes_through_persistent_effect_runtime_without_cold_subprocesses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeRemoteError

    # Ensure persistent Effect RPC is warm, then forbid any new subprocess.run calls.
    warmup = adapter.validate_domain_pack_manifest(_sample_manifest())
    assert warmup["ok"] is True

    def _forbid_subprocess(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"unexpected cold subprocess spawn: {args!r}")

    monkeypatch.setattr(subprocess, "run", _forbid_subprocess)
    validated = adapter.validate_domain_pack_manifest(_sample_manifest())
    assert validated["ok"] is True
    assert validated["manifest_digest"] == warmup["manifest_digest"]

    receipt = adapter.qualify_domain_pack_execution(
        _sample_manifest(),
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard={
            "ready": True,
            "reason": "loopback_only",
            "telemetry_suppressed": True,
        },
        mounted_verify_tree_packs=[],
        available_capabilities=["sample.operator.run"],
    )
    assert receipt["qualified"] is True

    # Transport error wrapping preserves DomainPackManifestTransportError contract.
    monkeypatch.setattr(
        adapter,
        "effect_runtime_result",
        lambda method, params: (_ for _ in ()).throw(
            EffectRuntimeRemoteError(
                "synthetic remote error",
                error_kind="internal",
                diagnostic_code="internal_error",
            )
        ),
    )
    with pytest.raises(adapter.DomainPackManifestTransportError, match="domain_pack.manifest.validate"):
        adapter.validate_domain_pack_manifest(_sample_manifest())


def test_microkernel_optional_wheel_split_and_rollback_qualification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.capabilities import catalog

    # Simulate standalone loopx-core without optional companion wheel installed.
    monkeypatch.setattr(catalog, "monolithic_cli_available", lambda: False)
    monkeypatch.setattr(
        catalog,
        "inspect_benchmark_toolkit_distribution",
        lambda *, builtin_cli_present=False: {
            "distribution": "loopx-capability-benchmark-toolkit",
            "installed": False,
            "ready": False,
            "version": None,
            "core_version": "2.4.5",
            "reason": "not_installed",
        },
    )
    core_only_obs = catalog.domain_pack_capability_observations()
    by_id = {obs["capability_id"]: obs for obs in core_only_obs}
    assert by_id["change-quality-qualification"]["ready"] is True
    assert by_id["benchmark-toolkit"]["installed"] is False
    assert by_id["benchmark-toolkit"]["ready"] is False

    ready_guard = {
        "ready": True,
        "reason": "loopback_only",
        "telemetry_suppressed": True,
    }
    # Optional split capability degrades cleanly when absent from microkernel.
    optional_manifest = _sample_manifest(
        builtin_capabilities=[
            {"capability_id": "change-quality-qualification", "required": True},
            {"capability_id": "benchmark-toolkit", "required": False},
        ]
    )
    degraded = adapter.qualify_domain_pack_execution(
        optional_manifest,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard=ready_guard,
        mounted_verify_tree_packs=[],
        available_capabilities=["sample.operator.run"],
        registered_capabilities=core_only_obs,
    )
    assert degraded["qualified"] is True, degraded

    # Required split capability fails closed when absent or after wheel rollback.
    required_manifest = _sample_manifest(
        builtin_capabilities=[
            {"capability_id": "change-quality-qualification", "required": True},
            {"capability_id": "benchmark-toolkit", "required": True},
        ]
    )
    blocked = adapter.qualify_domain_pack_execution(
        required_manifest,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard=ready_guard,
        mounted_verify_tree_packs=[],
        available_capabilities=["sample.operator.run"],
        registered_capabilities=core_only_obs,
    )
    assert blocked["qualified"] is False
    assert any(
        v["code"] == "builtin_capability_not_ready"
        and "benchmark-toolkit" in v["message"]
        for v in blocked["violations"]
    )

    # Installing the companion wheel qualifies the required manifest; rolling it back fails closed again.
    monkeypatch.setattr(
        catalog,
        "inspect_benchmark_toolkit_distribution",
        lambda *, builtin_cli_present=False: {
            "distribution": "loopx-capability-benchmark-toolkit",
            "installed": True,
            "ready": True,
            "version": "2.4.5",
            "core_version": "2.4.5",
            "reason": None,
        },
    )
    installed_obs = catalog.domain_pack_capability_observations()
    qualified = adapter.qualify_domain_pack_execution(
        required_manifest,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard=ready_guard,
        mounted_verify_tree_packs=[],
        available_capabilities=["sample.operator.run"],
        registered_capabilities=installed_obs,
    )
    assert qualified["qualified"] is True, qualified

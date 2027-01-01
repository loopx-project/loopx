"""Machine-configured private VerifyTree mount, execution, and receipt checks for PR review.

Reuses the single-authority pack resolver in
``loopx.capabilities.machine_configuration.verify_tree_packs`` and the
public-safe ``held_out_verify_tree_attestation_v0`` validator in
``loopx.control_plane.runtime.held_out_verify_tree_attestation`` without leaking local
filesystem paths, private suite paths, or held-out case contents.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ...control_plane.runtime.held_out_verify_tree_attestation import (
    HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA_VERSION,
    _inspect_held_out_verify_tree_attestation,
)
from ...control_plane.runtime.public_safety import validate_public_safe_value
from ..machine_configuration.verify_tree_packs import (
    _load_external_pack_bindings,
    _resolve_manifest_sha256,
    _resolve_mounted_pack_checkouts,
    _resolve_pack_git_head,
    _run_mounted_external_pack_attestation,
    read_configured_verify_tree_packs,
)

PRIVATE_VERIFY_TREES_MOUNT_ENV = "LOOPX_PRIVATE_VERIFY_TREES_DIR"
PRIVATE_VERIFY_TREE_MOUNT_SCHEMA = "private_verify_tree_mount_v0"
PRIVATE_VERIFY_TREE_EXECUTION_SCHEMA = "private_verify_tree_execution_v0"

_PREFLIGHT_ONLY_MODES = frozenset(
    {"preflight_only", "mount_only", "dry_run", "declared_only", "verified_only"}
)
_SKIP_REASONS = frozenset(
    {"skipped_unmounted_public_contributor", "skipped_not_applicable"}
)
_UNAVAILABLE_STATUSES = frozenset(
    {
        "unavailable_unmounted",
        "unavailable_empty_mount",
        "unavailable_unauthorized",
        "unavailable_version_mismatch",
    }
)
# Machine pack configuration and external bindings use different held-out labels.
_L3_TIERS = ("L3_held_out", "L3_private_eval")
_L3_ALLOWED_RECEIPT_FIELDS = frozenset(
    {
        "schema_version",
        "target_repository",
        "target_exact_head",
        "pack_id",
        "tier",
        "status",
        "execution_mode",
        "required",
        "skip_reason",
        "receipt_freshness",
        "attestation",
        "failure_attribution",
    }
)


def _bare_sha256(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if cleaned.startswith("sha256:"):
        cleaned = cleaned[len("sha256:") :]
    return cleaned if len(cleaned) == 64 else None


def _compute_attestation_sha256(attestation: Mapping[str, Any]) -> str:
    unsigned = {
        str(k): v
        for k, v in attestation.items()
        if str(k) != "attestation_sha256"
    }
    canonical = json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _inspect_verify_tree_mount_root(root: Path) -> tuple[bool, int]:
    """Return ``(has_content, pack_count)`` for one local VerifyTree root without leaking paths."""
    packs_dir = root / "packs"
    if packs_dir.is_dir():
        pack_entries = [
            entry
            for entry in packs_dir.iterdir()
            if not entry.name.startswith(".")
            and (entry.is_dir() or entry.suffix in {".json", ".py"})
        ]
        return bool(pack_entries), len(pack_entries)
    root_entries = [entry for entry in root.iterdir() if not entry.name.startswith(".")]
    return bool(root_entries), 0


def _resolve_machine_verify_tree_mount(
    runtime_root: Path,
    *,
    repo_root: Path | None = None,
) -> dict[str, Any] | None:
    """Resolve private VerifyTree packs from machine configuration with binding checks."""
    try:
        configured = read_configured_verify_tree_packs(runtime_root)
    except PermissionError:
        return {
            "schema_version": PRIVATE_VERIFY_TREE_MOUNT_SCHEMA,
            "status": "unavailable_unauthorized",
            "mount_source": "machine_configuration",
            "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
            "public_redaction_required": True,
        }
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return {
            "schema_version": PRIVATE_VERIFY_TREE_MOUNT_SCHEMA,
            "status": "unavailable_unmounted",
            "mount_source": "machine_configuration",
            "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
            "public_redaction_required": True,
        }
    if not configured:
        return None

    bindings = _load_external_pack_bindings(repo_root)
    mounted_packs: list[dict[str, Any]] = []
    mismatch_reasons: list[str] = []
    saw_existing_dir = False
    saw_unauthorized = False
    verified_count = 0

    for entry in configured:
        if not isinstance(entry, Mapping):
            continue
        raw_path = entry.get("local_path")
        pack_id = str(entry.get("pack_id") or "").strip()
        repository = str(entry.get("repository") or "").strip()
        access_mode = str(entry.get("access_mode") or "read_only").strip()
        tiers = [str(t).strip() for t in (entry.get("tiers") or []) if str(t).strip()]
        text = str(raw_path).strip() if isinstance(raw_path, (str, Path)) else ""
        if not text:
            continue
        try:
            root = Path(text).expanduser()
            if not root.exists():
                continue
            if not root.is_dir():
                continue
            saw_existing_dir = True
            pack_subdir = root / "packs" / pack_id if pack_id else None
            if pack_subdir is not None and (root / "packs").is_dir():
                if not pack_subdir.is_dir():
                    continue
                entries = [item for item in pack_subdir.iterdir() if not item.name.startswith(".")]
                has_content = bool(entries)
            else:
                has_content, _nested_count = _inspect_verify_tree_mount_root(root)
            if not has_content:
                continue

            git_head = _resolve_pack_git_head(root)
            manifest_path = (root / "packs" / pack_id / "manifest.json") if pack_id else None
            manifest_sha = _resolve_manifest_sha256(root, pack_id) if pack_id else None
            binding = bindings.get(pack_id) if pack_id else None

            pack_mismatches: list[str] = []
            if manifest_path is not None and manifest_path.is_file():
                try:
                    raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError, ValueError):
                    raw_manifest = None
                if not isinstance(raw_manifest, Mapping):
                    pack_mismatches.append("manifest_invalid")
                elif (
                    raw_manifest.get("schema_version") == "domain_verify_tree_pack_manifest_v2"
                    and manifest_sha is None
                ):
                    pack_mismatches.append("manifest_digest_unverifiable")
            if binding is not None:
                bound_repo = binding.get("repository")
                if bound_repo and repository and bound_repo != repository:
                    pack_mismatches.append("repository_mismatch")
                bound_rev = binding.get("pinned_revision")
                if bound_rev and git_head != bound_rev:
                    pack_mismatches.append("pinned_revision_mismatch")
                bound_sha = binding.get("manifest_sha256")
                if bound_sha and manifest_sha != bound_sha:
                    pack_mismatches.append("manifest_sha256_mismatch")

            if pack_mismatches:
                mismatch_reasons.extend(pack_mismatches)
                continue

            pin_verified = bool(
                binding is not None
                and git_head is not None
                and manifest_sha is not None
                and (not binding.get("repository") or binding.get("repository") == repository)
                and (not binding.get("pinned_revision") or binding.get("pinned_revision") == git_head)
                and (not binding.get("manifest_sha256") or binding.get("manifest_sha256") == manifest_sha)
            )
            if pin_verified:
                verified_count += 1
            mounted_packs.append(
                {
                    "pack_id": pack_id,
                    "repository": repository,
                    "tiers": tiers,
                    "access_mode": access_mode,
                    "status": "mounted_verified" if pin_verified else "mounted_unverified",
                    "pinned_revision": git_head,
                    "manifest_sha256": manifest_sha,
                    "opaque_receipt_only": any(t in _L3_TIERS for t in tiers),
                }
            )
        except PermissionError:
            saw_unauthorized = True
            continue
        except OSError:
            continue

    if mismatch_reasons:
        return {
            "schema_version": PRIVATE_VERIFY_TREE_MOUNT_SCHEMA,
            "status": "unavailable_version_mismatch",
            "mount_source": "machine_configuration",
            "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
            "mismatch_reasons": sorted(set(mismatch_reasons)),
            "public_redaction_required": True,
        }
    if mounted_packs:
        return {
            "schema_version": PRIVATE_VERIFY_TREE_MOUNT_SCHEMA,
            "status": "mounted_available",
            "mount_source": "machine_configuration",
            "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
            "pack_count": len(mounted_packs),
            "verified_pack_count": verified_count,
            "packs": mounted_packs,
            "public_redaction_required": True,
        }
    if saw_unauthorized:
        status = "unavailable_unauthorized"
    elif saw_existing_dir:
        status = "unavailable_empty_mount"
    else:
        status = "unavailable_unmounted"
    return {
        "schema_version": PRIVATE_VERIFY_TREE_MOUNT_SCHEMA,
        "status": status,
        "mount_source": "machine_configuration",
        "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
        "public_redaction_required": True,
    }


def resolve_private_verify_tree_mount(
    *,
    mount_dir: str | Path | None = None,
    goal: Mapping[str, Any] | None = None,
    runtime_root: str | Path | None = None,
    repo_root: str | Path | None = None,
) -> dict[str, Any]:
    """Resolve optional private VerifyTree pack mount without leaking local paths."""
    raw_dir: object = mount_dir
    if raw_dir is None or (isinstance(raw_dir, str) and not raw_dir.strip()):
        raw_dir = os.environ.get(PRIVATE_VERIFY_TREES_MOUNT_ENV)
    if (
        raw_dir is None or (isinstance(raw_dir, str) and not raw_dir.strip())
    ) and isinstance(goal, Mapping):
        metadata = goal.get("metadata")
        if isinstance(metadata, Mapping):
            raw_dir = metadata.get("private_verify_trees_dir")
        if raw_dir is None or (isinstance(raw_dir, str) and not raw_dir.strip()):
            raw_dir = goal.get("private_verify_trees_dir")
    text = str(raw_dir).strip() if isinstance(raw_dir, (str, Path)) else ""
    if not text:
        if runtime_root is not None:
            resolved_repo = Path(repo_root).expanduser() if repo_root is not None else None
            machine_status = _resolve_machine_verify_tree_mount(
                Path(runtime_root),
                repo_root=resolved_repo,
            )
            if machine_status is not None:
                return machine_status
        return {
            "schema_version": PRIVATE_VERIFY_TREE_MOUNT_SCHEMA,
            "status": "skipped_unmounted_public_contributor",
            "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
            "public_redaction_required": True,
        }
    try:
        root = Path(text).expanduser()
        if not root.is_dir():
            return {
                "schema_version": PRIVATE_VERIFY_TREE_MOUNT_SCHEMA,
                "status": "unavailable_unmounted",
                "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
                "public_redaction_required": True,
            }
        has_content, pack_count = _inspect_verify_tree_mount_root(root)
    except PermissionError:
        return {
            "schema_version": PRIVATE_VERIFY_TREE_MOUNT_SCHEMA,
            "status": "unavailable_unauthorized",
            "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
            "public_redaction_required": True,
        }
    except OSError:
        return {
            "schema_version": PRIVATE_VERIFY_TREE_MOUNT_SCHEMA,
            "status": "unavailable_unmounted",
            "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
            "public_redaction_required": True,
        }
    if not has_content:
        return {
            "schema_version": PRIVATE_VERIFY_TREE_MOUNT_SCHEMA,
            "status": "unavailable_empty_mount",
            "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
            "public_redaction_required": True,
        }
    return {
        "schema_version": PRIVATE_VERIFY_TREE_MOUNT_SCHEMA,
        "status": "mounted_available",
        "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
        "pack_count": pack_count,
        "public_redaction_required": True,
    }


def private_verify_tree_applicability(
    *,
    areas: set[str],
    area_classes: set[str],
    mount_status: Mapping[str, Any],
) -> dict[str, Any]:
    """Classify whether private VerifyTree suites apply to a PR without running them blindly."""
    status = str(mount_status.get("status") or "skipped_unmounted_public_contributor")
    docs_only = bool(areas) and areas <= {"public_docs", "public_entry_or_policy"}
    runtime_or_policy = bool(area_classes & {"product_runtime", "behavioral_policy"})
    applicable = runtime_or_policy and not docs_only
    if not applicable:
        return {
            "applicable": False,
            "execution_disposition": "skipped_not_applicable",
            "reason": "non_runtime_or_docs_only_change",
            "recommended_tiers": [],
            "l3_opaque_receipt_only": True,
        }
    if status == "skipped_unmounted_public_contributor":
        return {
            "applicable": True,
            "execution_disposition": "skipped_unmounted_public_contributor",
            "reason": "unmounted_public_contributor",
            "recommended_tiers": [],
            "l3_opaque_receipt_only": True,
        }
    if status != "mounted_available":
        return {
            "applicable": True,
            "execution_disposition": status,
            "reason": "mounted_pack_unavailable_or_mismatched",
            "recommended_tiers": [],
            "l3_opaque_receipt_only": True,
        }
    raw_packs = mount_status.get("packs")
    tiers: list[str] = []
    if isinstance(raw_packs, list):
        for pack in raw_packs:
            if isinstance(pack, Mapping):
                for tier in pack.get("tiers") or []:
                    if isinstance(tier, str) and tier and tier not in tiers:
                        tiers.append(tier)
    if not tiers:
        tiers = ["L2_private_deep"]
    return {
        "applicable": True,
        "execution_disposition": "run_applicable_packs",
        "reason": "runtime_or_policy_change_with_mounted_packs",
        "recommended_tiers": tiers,
        "l3_opaque_receipt_only": True,
    }


def _git_head_sha(repo_root: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip().lower()
    return sha if len(sha) in {40, 64} else None


def run_private_verify_tree_for_review(
    *,
    runtime_root: Path | None,
    core_repo_root: Path,
    target_repository: str,
    target_exact_head: str,
    pack_id: str | None = None,
    suite: str | None = None,
    preflight_only: bool = False,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """Execute one mounted private VerifyTree pack in isolation and bind a public-safe receipt."""
    parts = target_exact_head.strip().split("@", 1)
    if len(parts) != 2 or not parts[1].strip():
        raise ValueError("target_exact_head must be NUMBER@HEAD_OID")
    expected_head_oid = parts[1].strip().lower()

    mount_status = resolve_private_verify_tree_mount(
        runtime_root=runtime_root,
        repo_root=core_repo_root,
    )
    if mount_status.get("status") != "mounted_available":
        return {
            "schema_version": PRIVATE_VERIFY_TREE_EXECUTION_SCHEMA,
            "ok": False,
            "status": str(mount_status.get("status") or "unavailable_unmounted"),
            "execution_mode": "not_executed",
            "target_repository": target_repository,
            "target_exact_head": target_exact_head,
            "mount_status": mount_status,
            "public_redaction_required": True,
        }

    observed_core_head = _git_head_sha(core_repo_root)
    if observed_core_head != expected_head_oid:
        return {
            "schema_version": PRIVATE_VERIFY_TREE_EXECUTION_SCHEMA,
            "ok": False,
            "status": "wrong_head",
            "execution_mode": "not_executed",
            "target_repository": target_repository,
            "target_exact_head": target_exact_head,
            "observed_core_head": observed_core_head,
            "public_redaction_required": True,
        }

    mounted_packs = mount_status.get("packs") if isinstance(mount_status.get("packs"), list) else []
    selected_pack: Mapping[str, Any] | None = None
    if pack_id:
        for item in mounted_packs:
            if isinstance(item, Mapping) and item.get("pack_id") == pack_id:
                selected_pack = item
                break
        if selected_pack is None:
            return {
                "schema_version": PRIVATE_VERIFY_TREE_EXECUTION_SCHEMA,
                "ok": False,
                "status": "unavailable_unmounted",
                "execution_mode": "not_executed",
                "target_repository": target_repository,
                "target_exact_head": target_exact_head,
                "pack_id": pack_id,
                "public_redaction_required": True,
            }
    elif mounted_packs:
        selected_pack = next(
            (
                item
                for item in mounted_packs
                if isinstance(item, Mapping) and "L2_private_deep" in (item.get("tiers") or [])
            ),
            mounted_packs[0],
        )

    if selected_pack is None or runtime_root is None:
        return {
            "schema_version": PRIVATE_VERIFY_TREE_EXECUTION_SCHEMA,
            "ok": False,
            "status": "unavailable_unmounted",
            "execution_mode": "not_executed",
            "target_repository": target_repository,
            "target_exact_head": target_exact_head,
            "public_redaction_required": True,
        }

    resolved_pack_id = str(selected_pack["pack_id"])
    resolved_tiers = list(selected_pack.get("tiers") or [])
    resolved_tier = resolved_tiers[0] if resolved_tiers else "L2_private_deep"

    if preflight_only:
        return {
            "schema_version": PRIVATE_VERIFY_TREE_EXECUTION_SCHEMA,
            "ok": False,
            "status": "preflight_only",
            "execution_mode": "preflight_only",
            "target_repository": target_repository,
            "target_exact_head": target_exact_head,
            "pack_id": resolved_pack_id,
            "tier": resolved_tier,
            "mount_status": mount_status,
            "public_redaction_required": True,
        }

    checkouts = _resolve_mounted_pack_checkouts(runtime_root)
    pack_repo_root = checkouts.get(resolved_pack_id)
    if pack_repo_root is None:
        return {
            "schema_version": PRIVATE_VERIFY_TREE_EXECUTION_SCHEMA,
            "ok": False,
            "status": "unavailable_unmounted",
            "execution_mode": "not_executed",
            "target_repository": target_repository,
            "target_exact_head": target_exact_head,
            "pack_id": resolved_pack_id,
            "public_redaction_required": True,
        }

    attestation = _run_mounted_external_pack_attestation(
        pack_repo_root=pack_repo_root,
        pack_id=resolved_pack_id,
        core_repo_root=core_repo_root,
        suite=suite,
        timeout_seconds=timeout_seconds,
    )
    receipt_status = (
        "passed"
        if attestation.get("exit_code") == 0 and attestation.get("failed_count") == 0
        else "failed"
    )
    receipt: dict[str, Any] = {
        "schema_version": PRIVATE_VERIFY_TREE_EXECUTION_SCHEMA,
        "target_repository": target_repository,
        "target_exact_head": target_exact_head,
        "pack_id": resolved_pack_id,
        "tier": str(attestation.get("tier") or resolved_tier),
        "status": receipt_status,
        "execution_mode": "isolated_execution",
        "required": True,
        "receipt_freshness": "current",
        "attestation": attestation,
    }
    check_blockers: list[str] = []
    check_private_verify_tree_receipts(
        blockers=check_blockers,
        receipts=[receipt],
        target_repository=target_repository,
        target_exact_head=target_exact_head,
        head_oid=expected_head_oid,
        mount_status=mount_status,
        failure_attribution_contract=None,
    )
    receipt["ok"] = receipt_status == "passed" and not check_blockers
    if check_blockers:
        receipt["validation_blockers"] = check_blockers
    return receipt


def check_private_verify_tree_receipts(
    *,
    blockers: list[str],
    receipts: object,
    target_repository: str | None,
    target_exact_head: str | None,
    head_oid: str,
    mount_status: Mapping[str, Any] | None,
    failure_attribution_contract: Mapping[str, Any] | None,
) -> None:
    """Validate optional private VerifyTree execution receipts fail-closed."""
    if receipts is None:
        return
    if not isinstance(receipts, list):
        blockers.append("private_verify_tree:receipts_not_array")
        return

    mounted_by_id: dict[str, Mapping[str, Any]] = {}
    if isinstance(mount_status, Mapping) and isinstance(mount_status.get("packs"), list):
        for entry in mount_status["packs"]:
            if isinstance(entry, Mapping) and isinstance(entry.get("pack_id"), str):
                mounted_by_id[entry["pack_id"]] = entry

    norm_target_repo = target_repository.strip().casefold() if isinstance(target_repository, str) and target_repository.strip() else None
    norm_head = head_oid.strip().lower()

    for idx, raw in enumerate(receipts):
        key = f"private_verify_tree[{idx}]"
        if not isinstance(raw, Mapping):
            blockers.append(f"{key}:not_object")
            continue
        try:
            validate_public_safe_value(raw, path=key)
        except ValueError:
            blockers.append(f"{key}:private_content_leak")

        status = str(raw.get("status") or "").strip()
        execution_mode = str(raw.get("execution_mode") or "").strip()
        required = raw.get("required")
        if required is not None and type(required) is not bool:
            blockers.append(f"{key}:required_not_boolean")
        is_required = required is True
        tier = str(raw.get("tier") or "").strip()

        attestation = raw.get("attestation")
        att = attestation if isinstance(attestation, Mapping) else {}
        pack_id = str(raw.get("pack_id") or att.get("pack_id") or "").strip()
        mounted_pack = mounted_by_id.get(pack_id)
        held_out = tier in _L3_TIERS or att.get("tier") in _L3_TIERS
        if held_out or (mounted_pack and mounted_pack.get("opaque_receipt_only") is True):
            # The runner appends a boolean ok after checking the receipt. It is
            # never proof of success and cannot carry arbitrary output.
            extra = raw.keys() - _L3_ALLOWED_RECEIPT_FIELDS
            if extra and not (extra == {"ok"} and type(raw["ok"]) is bool):
                blockers.append(f"{key}:l3_opaque_receipt_violation")

        # Repository & exact-head binding checks apply to all non-skipped receipts.
        receipt_repo = raw.get("target_repository")
        if norm_target_repo and isinstance(receipt_repo, str) and receipt_repo.strip():
            if receipt_repo.strip().casefold() != norm_target_repo:
                blockers.append(f"{key}:repository_mismatch")
        elif norm_target_repo and status in {"passed", "failed"}:
            blockers.append(f"{key}:missing_target_repository")

        receipt_exact_head = raw.get("target_exact_head")
        if target_exact_head and isinstance(receipt_exact_head, str) and receipt_exact_head.strip():
            if receipt_exact_head.strip().lower() != target_exact_head.strip().lower():
                blockers.append(f"{key}:wrong_head")
        elif target_exact_head and status in {"passed", "failed"}:
            blockers.append(f"{key}:missing_target_exact_head")

        if str(raw.get("receipt_freshness") or "").strip() == "stale":
            blockers.append(f"{key}:stale_receipt")

        if execution_mode in _PREFLIGHT_ONLY_MODES:
            if status == "passed" or is_required:
                blockers.append(f"{key}:preflight_only_cannot_claim_passed")
            continue

        if status == "skipped":
            skip_reason = str(raw.get("skip_reason") or "").strip()
            if skip_reason not in _SKIP_REASONS:
                blockers.append(f"{key}:invalid_skip_reason")
            continue

        if status in _UNAVAILABLE_STATUSES:
            if is_required:
                blockers.append(f"{key}:{status}")
            continue

        if status not in {"passed", "failed"}:
            blockers.append(f"{key}:invalid_status")
            continue

        if not isinstance(attestation, Mapping):
            blockers.append(f"{key}:missing_attestation")
            continue
        if attestation.get("verified_only") is True:
            blockers.append(f"{key}:preflight_only_cannot_claim_passed")
            continue

        check = _inspect_held_out_verify_tree_attestation(
            attestation,
            expected_commit=norm_head or None,
        )
        for err in check.errors:
            blockers.append(f"{key}:{err}")
        for issue in check.qualification_issues:
            if issue == "held_out_verify_tree_attestation_commit_mismatch":
                blockers.append(f"{key}:wrong_head")
            elif issue == "held_out_verify_tree_attestation_failed":
                if status == "passed":
                    blockers.append(f"{key}:failing_attestation_cannot_claim_passed")
            else:
                blockers.append(f"{key}:{issue}")

        if (
            attestation.get("schema_version") == HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA_VERSION
            and isinstance(attestation.get("attestation_sha256"), str)
            and not check.errors
        ):
            expected_sig = _compute_attestation_sha256(attestation)
            if expected_sig != str(attestation["attestation_sha256"]).strip().lower():
                blockers.append(f"{key}:attestation_sha256_mismatch")

        if status == "passed" and "ok" in raw and raw["ok"] is not True:
            blockers.append(f"{key}:inconsistent_success")
        att_tier = attestation.get("tier")
        tiers = mounted_pack.get("tiers") if mounted_pack else None
        if (tier and tier != att_tier and not (tier in _L3_TIERS and att_tier in _L3_TIERS)) or (
            tiers and att_tier not in tiers
            and not (att_tier in _L3_TIERS and any(t in _L3_TIERS for t in tiers))
        ):
            blockers.append(f"{key}:tier_mismatch")
        if pack_id and isinstance(attestation.get("pack_id"), str) and attestation["pack_id"] != pack_id:
            blockers.append(f"{key}:pack_id_mismatch")
        if mounted_pack is not None:
            mounted_rev = str(mounted_pack.get("pinned_revision") or "").strip().lower()
            att_rev = str(attestation.get("pinned_tree_sha") or "").strip().lower()
            if mounted_rev and att_rev and mounted_rev != att_rev:
                blockers.append(f"{key}:version_mismatch")
            mounted_sha = _bare_sha256(mounted_pack.get("manifest_sha256"))
            att_sha = _bare_sha256(attestation.get("manifest_sha256"))
            if mounted_sha and att_sha and mounted_sha != att_sha:
                blockers.append(f"{key}:manifest_mismatch")

        if status == "failed" or attestation.get("exit_code") != 0 or attestation.get("failed_count", 0) != 0:
            if status == "passed":
                blockers.append(f"{key}:failing_attestation_cannot_claim_passed")
            attribution = raw.get("failure_attribution")
            if not isinstance(attribution, Mapping):
                blockers.append(f"{key}:failure_attribution_missing")
                continue
            disposition = attribution.get("disposition")
            if disposition == "pr_regression":
                blockers.append(f"{key}:pr_regression_failure")
                continue
            allowed_non_blocking = (
                failure_attribution_contract.get("non_blocking_dispositions")
                if isinstance(failure_attribution_contract, Mapping)
                else ["pre_existing_unrelated", "external_environment"]
            )
            if disposition not in allowed_non_blocking:
                blockers.append(f"{key}:attributable_or_unresolved_failure")
                continue
            for common_field in ("evidence_ref", "reason"):
                if not isinstance(attribution.get(common_field), str) or not attribution[common_field].strip():
                    blockers.append(f"{key}:missing_attribution_{common_field}")
            if disposition == "pre_existing_unrelated":
                base_sig = attribution.get("baseline_failure_signature")
                head_sig = attribution.get("head_failure_signature")
                base_rev = attribution.get("base_revision")
                head_rev = attribution.get("head_revision")
                if not isinstance(base_sig, str) or not base_sig.strip() or base_sig != head_sig:
                    blockers.append(f"{key}:failure_signature_changed")
                if not isinstance(base_rev, str) or not base_rev.strip() or base_rev == head_rev:
                    blockers.append(f"{key}:base_and_head_not_distinct")
            else:
                for ext_field in ("failing_service_or_tool", "changed_invariant_alternative_evidence"):
                    if not isinstance(attribution.get(ext_field), str) or not attribution[ext_field].strip():
                        blockers.append(f"{key}:missing_attribution_{ext_field}")


__all__ = [
    "PRIVATE_VERIFY_TREES_MOUNT_ENV",
    "PRIVATE_VERIFY_TREE_EXECUTION_SCHEMA",
    "PRIVATE_VERIFY_TREE_MOUNT_SCHEMA",
    "check_private_verify_tree_receipts",
    "private_verify_tree_applicability",
    "resolve_private_verify_tree_mount",
    "run_private_verify_tree_for_review",
]

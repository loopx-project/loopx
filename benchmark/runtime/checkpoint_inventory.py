"""Read-only public-safe inventory and ABBA readiness audit for sealed bench_ckpt archives.

Scans local ``bench_ckpt`` entity bundles (and optional sidecar qualification
receipts such as saturated baseline JSON files), runs ``verify_bench_ckpt`` in
read-only mode, classifies legacy vs. hardened readiness (tool-schema pin,
frozen judge digest, active-compute accounting, saturation exclusion), and
reports stage/task diversity gaps without leaking local filesystem paths.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Mapping, Sequence

from benchmark.runtime.bench_ckpt import verify_bench_ckpt


CHECKPOINT_INVENTORY_SCHEMA_VERSION = "benchmark_checkpoint_inventory_v0"

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_LOCAL_PATH_RE = re.compile(
    r"(?:file://[^\s'\"<>]+|(?<![A-Za-z0-9._-])/(?:Users|home|private|tmp|var|opt|etc|Volumes)/[^\s'\"<>:,;)]+|[A-Za-z]:\\[^\s'\"<>:,;)]+)"
)
_SAFE_LABEL_RE = re.compile(r"[^A-Za-z0-9._:/-]+")


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _as_optional_hex64(value: object) -> str | None:
    if isinstance(value, str) and _HEX64_RE.fullmatch(value):
        return value
    return None


def _as_optional_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
        if math.isfinite(parsed):
            return parsed
    return None


def _as_optional_non_negative_float(value: object) -> float | None:
    parsed = _as_optional_float(value)
    if parsed is None or parsed < 0.0:
        return None
    return parsed


def _as_optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _as_optional_str(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def _sanitize_label(path: Path, *, root: Path | None = None, explicit: str | None = None) -> str:
    if explicit is not None and explicit.strip():
        candidate = explicit.strip()
    elif root is not None:
        try:
            candidate = path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            candidate = f"{path.parent.name}/{path.name}" if path.parent.name else path.name
    else:
        candidate = f"{path.parent.name}/{path.name}" if path.parent.name else path.name
    candidate = candidate.lstrip("/").replace("..", "")
    candidate = _SAFE_LABEL_RE.sub("_", candidate).strip("/")
    return candidate or "bundle"


def sanitize_public_error(message: str) -> str:
    """Redact host filesystem paths from verification error messages."""
    redacted = _LOCAL_PATH_RE.sub("<local_path>", message)
    redacted = " ".join(redacted.split())
    return redacted[:240]


def classify_stage_bucket(stage: str | None) -> str:
    if not stage:
        return "unknown"
    lowered = stage.strip().lower()
    if lowered.startswith("early"):
        return "early"
    if lowered.startswith("mid"):
        return "mid"
    if lowered.startswith("deep"):
        return "deep"
    return "other"


def _compute_external_judge_assets_digest(
    manifest: Mapping[str, Any] | None,
) -> tuple[int, str | None]:
    if not isinstance(manifest, Mapping):
        return 0, None
    artifact_witness = manifest.get("artifact_witness")
    if not isinstance(artifact_witness, Mapping):
        return 0, None
    entries = artifact_witness.get("external_state")
    if not isinstance(entries, list):
        return 0, None
    files: list[dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("kind") != "file":
            continue
        rel_path = _as_optional_str(entry.get("path"))
        digest = _as_optional_hex64(entry.get("sha256"))
        if rel_path is None or digest is None:
            continue
        files.append({"path": rel_path, "sha256": digest})
    if not files:
        return 0, None
    files.sort(key=lambda item: item["path"])
    return len(files), _canonical_sha256(files)


@dataclass(frozen=True)
class CheckpointBundleRecord:
    bundle_label: str
    ok: bool
    integrity_verified: bool
    entity_archive_verified: bool
    checkpoint_sha256: str | None
    task_id: str | None
    stage: str | None
    stage_bucket: str
    score: float | None
    turn_id: str | None
    seq: int | None
    visible_history_sha256: str | None
    workspace_file_count: int
    settled_effect_count: int
    dead_end_count: int
    has_tool_schema_sha256: bool
    tool_schema_sha256: str | None
    has_frozen_judge_digest: bool
    frozen_judge_digest: str | None
    external_judge_asset_count: int
    external_judge_assets_sha256: str | None
    active_compute_seconds: float | None
    paired_eligible: bool
    paired_ineligible_reason: str | None
    readiness_status: str
    upgrade_actions: tuple[str, ...]
    error: str | None = None
    score_polarity: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "bundle_label": self.bundle_label,
            "ok": self.ok,
            "integrity_verified": self.integrity_verified,
            "entity_archive_verified": self.entity_archive_verified,
            "checkpoint_sha256": self.checkpoint_sha256,
            "task_id": self.task_id,
            "stage": self.stage,
            "stage_bucket": self.stage_bucket,
            "score": self.score,
            "score_polarity": self.score_polarity,
            "turn_id": self.turn_id,
            "seq": self.seq,
            "visible_history_sha256": self.visible_history_sha256,
            "workspace_file_count": self.workspace_file_count,
            "settled_effect_count": self.settled_effect_count,
            "dead_end_count": self.dead_end_count,
            "has_tool_schema_sha256": self.has_tool_schema_sha256,
            "tool_schema_sha256": self.tool_schema_sha256,
            "has_frozen_judge_digest": self.has_frozen_judge_digest,
            "frozen_judge_digest": self.frozen_judge_digest,
            "external_judge_asset_count": self.external_judge_asset_count,
            "external_judge_assets_sha256": self.external_judge_assets_sha256,
            "active_compute_seconds": self.active_compute_seconds,
            "paired_eligible": self.paired_eligible,
            "paired_ineligible_reason": self.paired_ineligible_reason,
            "readiness_status": self.readiness_status,
            "upgrade_actions": list(self.upgrade_actions),
            "error": self.error,
        }


@dataclass(frozen=True)
class SidecarQualificationRecord:
    label: str
    paired_eligible: bool
    saturated: bool
    total_score: float | None
    prior_score: float | None
    cases_ok: float | None
    cases_total: float | None
    ineligible_reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "paired_eligible": self.paired_eligible,
            "saturated": self.saturated,
            "total_score": self.total_score,
            "prior_score": self.prior_score,
            "cases_ok": self.cases_ok,
            "cases_total": self.cases_total,
            "ineligible_reason": self.ineligible_reason,
        }


@dataclass(frozen=True)
class CheckpointInventoryReport:
    schema_version: str
    total_bundles: int
    verified_bundles: int
    failed_bundles: int
    unique_verified_checkpoint_count: int
    duplicate_bundle_count: int
    ready_for_abba_count: int
    reseal_recommended_count: int
    ineligible_saturated_count: int
    unique_task_ids: tuple[str, ...]
    stage_counts: dict[str, int]
    single_task_concentration_warning: bool
    diversity_warnings: tuple[str, ...]
    bundles: tuple[CheckpointBundleRecord, ...]
    sidecar_qualifications: tuple[SidecarQualificationRecord, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "summary": {
                "total_bundles": self.total_bundles,
                "verified_bundles": self.verified_bundles,
                "failed_bundles": self.failed_bundles,
                "unique_verified_checkpoint_count": self.unique_verified_checkpoint_count,
                "duplicate_bundle_count": self.duplicate_bundle_count,
                "ready_for_abba_count": self.ready_for_abba_count,
                "reseal_recommended_count": self.reseal_recommended_count,
                "ineligible_saturated_count": self.ineligible_saturated_count,
                "unique_task_ids": list(self.unique_task_ids),
                "stage_counts": dict(self.stage_counts),
                "single_task_concentration_warning": self.single_task_concentration_warning,
                "diversity_warnings": list(self.diversity_warnings),
            },
            "bundles": [item.to_dict() for item in self.bundles],
            "sidecar_qualifications": [item.to_dict() for item in self.sidecar_qualifications],
        }


def _is_non_bench_ckpt_wrapper(checkpoint_json: Path) -> bool:
    """Return True for valid wrapper artifact sets (e.g. joint pin bundles) that wrap bench_ckpt."""
    try:
        payload = json.loads(checkpoint_json.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(payload, Mapping):
        return False
    if payload.get("schema_version") != "loopx_checkpoint_artifact_set_v0":
        return False
    point_meta = payload.get("point_metadata")
    if isinstance(point_meta, Mapping) and point_meta.get("schema_version") == "bench_ckpt_manifest_v0":
        return False
    components = payload.get("components")
    if not isinstance(components, list):
        return False
    comp_ids = {
        entry.get("id")
        for entry in components
        if isinstance(entry, Mapping) and isinstance(entry.get("id"), str)
    }
    return "bench_ckpt" in comp_ids and "workspace" not in comp_ids


def _is_bench_ckpt_manifest_file(checkpoint_json: Path) -> bool:
    """Return True when regular file checkpoint.json identifies a bench_ckpt_manifest_v0 entity."""
    if checkpoint_json.is_symlink() or not checkpoint_json.is_file():
        return False
    try:
        payload = json.loads(checkpoint_json.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(payload, Mapping):
        return False
    if payload.get("schema_version") != "loopx_checkpoint_artifact_set_v0":
        return False
    point_meta = payload.get("point_metadata")
    return isinstance(point_meta, Mapping) and point_meta.get("schema_version") == "bench_ckpt_manifest_v0"


def discover_checkpoint_bundles(
    root: Path,
    *,
    max_depth: int = 3,
    include_non_bench_ckpt_wrappers: bool = False,
) -> list[Path]:
    """Discover physical directories containing bench_ckpt checkpoint.json (+ components/ or broken entity)."""
    if max_depth < 0:
        raise ValueError("max_depth must be >= 0")
    resolved_root = Path(root).resolve(strict=True)
    if not resolved_root.is_dir():
        raise ValueError("Discovery root must be an existing directory")

    found: list[Path] = []
    for current_root, dirs, files in os.walk(resolved_root, followlinks=False):
        current_path = Path(current_root)
        rel_parts = () if current_path == resolved_root else current_path.relative_to(resolved_root).parts
        depth = len(rel_parts)

        dirs[:] = sorted(
            name for name in dirs
            if not (current_path / name).is_symlink() and not name.startswith(".")
        )
        if "checkpoint.json" in files:
            ckpt_json = current_path / "checkpoint.json"
            if "components" in dirs:
                if include_non_bench_ckpt_wrappers or not _is_non_bench_ckpt_wrapper(ckpt_json):
                    found.append(current_path)
                dirs.clear()
                continue
            if _is_bench_ckpt_manifest_file(ckpt_json):
                found.append(current_path)
                dirs.clear()
                continue
        if depth >= max_depth:
            dirs.clear()
    found.sort(key=lambda item: item.relative_to(resolved_root).as_posix() if item != resolved_root else "")
    return found


def _as_optional_score_polarity(value: object) -> str | None:
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned in ("higher_is_better", "lower_is_better"):
            return cleaned
    return None


def _extract_hardening_fields(
    verified: Mapping[str, Any],
) -> tuple[str | None, str | None, float | None, bool, str | None, int, str | None, str | None]:
    manifest = verified.get("manifest")
    point_metadata = manifest.get("point_metadata") if isinstance(manifest, Mapping) else None
    if not isinstance(point_metadata, Mapping):
        point_metadata = {}
    native_session = point_metadata.get("native_session")
    if not isinstance(native_session, Mapping):
        native_session = {}
    score_receipt = point_metadata.get("score_receipt")
    if not isinstance(score_receipt, Mapping):
        score_receipt = {}
    paired_eligibility = verified.get("paired_eligibility")
    if not isinstance(paired_eligibility, Mapping):
        paired_eligibility = point_metadata.get("paired_eligibility")
    if not isinstance(paired_eligibility, Mapping):
        paired_eligibility = {}

    tool_schema_sha256 = _as_optional_hex64(
        verified.get("tool_schema_sha256")
        or point_metadata.get("tool_schema_sha256")
        or native_session.get("tool_schema_sha256")
    )
    frozen_judge_digest = _as_optional_hex64(
        verified.get("frozen_judge_digest")
        or point_metadata.get("frozen_judge_digest")
        or score_receipt.get("frozen_judge_digest")
    )
    active_compute_seconds = _as_optional_non_negative_float(
        verified.get("active_compute_seconds")
        if verified.get("active_compute_seconds") is not None
        else point_metadata.get("active_compute_seconds")
    )

    raw_paired_eligible = verified.get("paired_eligible")
    if raw_paired_eligible is None:
        raw_paired_eligible = point_metadata.get("paired_eligible")
    if raw_paired_eligible is None:
        raw_paired_eligible = paired_eligibility.get("paired_eligible")
    invalid_paired_eligible = False
    if raw_paired_eligible is None:
        paired_eligible = True
    elif isinstance(raw_paired_eligible, bool):
        paired_eligible = raw_paired_eligible
    else:
        paired_eligible = False
        invalid_paired_eligible = True

    paired_ineligible_reason = _as_optional_str(
        verified.get("paired_ineligible_reason")
        or point_metadata.get("paired_ineligible_reason")
        or paired_eligibility.get("paired_ineligible_reason")
    )
    if invalid_paired_eligible and paired_ineligible_reason is None:
        paired_ineligible_reason = "invalid_paired_eligible_type"
    if paired_ineligible_reason is not None and paired_eligible:
        paired_eligible = False

    score_polarity = _as_optional_score_polarity(
        verified.get("score_polarity")
        or paired_eligibility.get("score_polarity")
        or point_metadata.get("score_polarity")
    )

    judge_count, judge_digest = _compute_external_judge_assets_digest(
        manifest if isinstance(manifest, Mapping) else None
    )
    return (
        tool_schema_sha256,
        frozen_judge_digest,
        active_compute_seconds,
        paired_eligible,
        paired_ineligible_reason,
        judge_count,
        judge_digest,
        score_polarity,
    )


def audit_checkpoint_bundle(
    bundle_dir: Path,
    *,
    root: Path | None = None,
    label: str | None = None,
    verify_fn: Callable[[Path], Mapping[str, Any]] = verify_bench_ckpt,
) -> CheckpointBundleRecord:
    """Verify and classify one sealed bench_ckpt bundle without mutating disk."""
    resolved = Path(bundle_dir).resolve(strict=False)
    bundle_label = _sanitize_label(resolved, root=root, explicit=label)
    try:
        verified = verify_fn(resolved)
    except Exception as exc:  # noqa: BLE001
        sanitized_error = sanitize_public_error(str(exc))
        is_pending_turn = "pending benchmark turn" in sanitized_error.lower()
        return CheckpointBundleRecord(
            bundle_label=bundle_label,
            ok=False,
            integrity_verified=False,
            entity_archive_verified=False,
            checkpoint_sha256=None,
            task_id=None,
            stage=None,
            stage_bucket="unknown",
            score=None,
            turn_id=None,
            seq=None,
            visible_history_sha256=None,
            workspace_file_count=0,
            settled_effect_count=0,
            dead_end_count=0,
            has_tool_schema_sha256=False,
            tool_schema_sha256=None,
            has_frozen_judge_digest=False,
            frozen_judge_digest=None,
            external_judge_asset_count=0,
            external_judge_assets_sha256=None,
            active_compute_seconds=None,
            paired_eligible=False,
            paired_ineligible_reason=(
                "pending_benchmark_turn" if is_pending_turn else "verification_failed"
            ),
            readiness_status="verification_failed",
            upgrade_actions=(
                ("recapture_at_settled_turn",) if is_pending_turn else ("repair_corrupted_bundle",)
            ),
            error=sanitized_error,
            score_polarity=None,
        )

    integrity_verified = verified.get("integrity_verified") is True
    entity_archive_verified = verified.get("entity_archive_verified") is True
    task_id = _as_optional_str(verified.get("task_id"))
    stage = _as_optional_str(verified.get("stage"))
    stage_bucket = classify_stage_bucket(stage)
    score = _as_optional_float(verified.get("score"))
    turn_id = _as_optional_str(verified.get("turn_id"))
    seq = _as_optional_int(verified.get("seq"))
    checkpoint_sha256 = _as_optional_hex64(verified.get("checkpoint_sha256"))
    visible_history_sha256 = _as_optional_hex64(verified.get("visible_history_sha256"))
    ok = (
        verified.get("ok") is True
        and integrity_verified
        and entity_archive_verified
        and checkpoint_sha256 is not None
        and score is not None
    )
    workspace_file_count = _as_optional_int(verified.get("workspace_file_count")) or 0
    settled_effects = verified.get("settled_effect_ids")
    settled_effect_count = len(settled_effects) if isinstance(settled_effects, list) else 0
    dead_ends = verified.get("dead_end_fingerprints")
    dead_end_count = len(dead_ends) if isinstance(dead_ends, list) else 0

    (
        tool_schema_sha256,
        frozen_judge_digest,
        active_compute_seconds,
        paired_eligible,
        paired_ineligible_reason,
        judge_asset_count,
        judge_assets_sha256,
        score_polarity,
    ) = _extract_hardening_fields(verified)

    has_tool_schema = tool_schema_sha256 is not None
    has_frozen_judge = frozen_judge_digest is not None

    upgrade_actions: list[str] = []
    if not ok:
        readiness_status = "verification_failed"
        upgrade_actions.append("repair_corrupted_bundle")
        paired_eligible = False
        paired_ineligible_reason = paired_ineligible_reason or "verification_failed"
    elif not paired_eligible:
        readiness_status = "ineligible_saturated"
        upgrade_actions.append("exclude_saturated_baseline")
        paired_ineligible_reason = paired_ineligible_reason or "paired_ineligible"
    else:
        if not has_tool_schema:
            upgrade_actions.append("reseal_with_tool_schema")
        if not has_frozen_judge:
            upgrade_actions.append("pin_frozen_judge_digest")
        if active_compute_seconds is None:
            upgrade_actions.append("record_active_compute_seconds")
        readiness_status = (
            "ready_for_abba"
            if (has_tool_schema and has_frozen_judge and active_compute_seconds is not None)
            else "reseal_recommended"
        )

    return CheckpointBundleRecord(
        bundle_label=bundle_label,
        ok=ok,
        integrity_verified=integrity_verified,
        entity_archive_verified=entity_archive_verified,
        checkpoint_sha256=checkpoint_sha256,
        task_id=task_id,
        stage=stage,
        stage_bucket=stage_bucket,
        score=score,
        turn_id=turn_id,
        seq=seq,
        visible_history_sha256=visible_history_sha256,
        workspace_file_count=workspace_file_count,
        settled_effect_count=settled_effect_count,
        dead_end_count=dead_end_count,
        has_tool_schema_sha256=has_tool_schema,
        tool_schema_sha256=tool_schema_sha256,
        has_frozen_judge_digest=has_frozen_judge,
        frozen_judge_digest=frozen_judge_digest,
        external_judge_asset_count=judge_asset_count,
        external_judge_assets_sha256=judge_assets_sha256,
        active_compute_seconds=active_compute_seconds,
        paired_eligible=paired_eligible,
        paired_ineligible_reason=paired_ineligible_reason,
        readiness_status=readiness_status,
        upgrade_actions=tuple(upgrade_actions),
        error=None,
        score_polarity=score_polarity,
    )


def audit_sidecar_qualification(
    path: Path,
    *,
    root: Path | None = None,
    label: str | None = None,
) -> SidecarQualificationRecord:
    """Inspect a sidecar baseline qualification JSON (e.g. grid.json) for saturation."""
    resolved = Path(path).resolve(strict=True)
    record_label = _sanitize_label(resolved, root=root, explicit=label or resolved.stem)
    payload = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError("Sidecar qualification JSON must be an object")

    cases_ok = _as_optional_float(
        payload.get("CASES_OK") if payload.get("CASES_OK") is not None else payload.get("cases_ok")
    )
    cases_total = _as_optional_float(
        payload.get("CASES_TOTAL")
        if payload.get("CASES_TOTAL") is not None
        else payload.get("cases_total")
    )
    if (cases_ok is not None and cases_ok < 0.0) or (cases_total is not None and cases_total < 0.0):
        raise ValueError("Sidecar qualification CASES_OK and CASES_TOTAL must be non-negative")
    if cases_ok is not None and cases_total is not None and cases_ok > cases_total:
        raise ValueError("Sidecar qualification CASES_OK cannot exceed CASES_TOTAL")
    total_score = _as_optional_float(
        payload.get("TOTAL_SCORE")
        if payload.get("TOTAL_SCORE") is not None
        else payload.get("total_score")
    )
    prior_score = _as_optional_float(
        payload.get("prior") if payload.get("prior") is not None else payload.get("prior_score")
    )

    raw_eligible = payload.get("paired_eligible")
    if raw_eligible is not None and not isinstance(raw_eligible, bool):
        raise ValueError("Sidecar qualification paired_eligible must be a JSON boolean")
    explicit_reason = _as_optional_str(payload.get("paired_ineligible_reason"))
    all_cases_passed = cases_ok is not None and cases_total is not None and cases_total > 0 and cases_ok >= cases_total
    score_matches_prior = total_score is not None and prior_score is not None and total_score == prior_score
    saturated = (raw_eligible is False) or (all_cases_passed and score_matches_prior)
    paired_eligible = (
        False
        if (saturated or explicit_reason is not None)
        else (True if raw_eligible is None else raw_eligible)
    )

    ineligible_reason: str | None = None
    if not paired_eligible:
        if explicit_reason is not None:
            ineligible_reason = explicit_reason
        elif all_cases_passed and score_matches_prior:
            ineligible_reason = "saturated_baseline_matches_prior_ceiling"
        else:
            ineligible_reason = "paired_eligible_false"

    return SidecarQualificationRecord(
        label=record_label,
        paired_eligible=paired_eligible,
        saturated=saturated,
        total_score=total_score,
        prior_score=prior_score,
        cases_ok=cases_ok,
        cases_total=cases_total,
        ineligible_reason=ineligible_reason,
    )


def build_checkpoint_inventory(
    bundle_dirs: Sequence[Path],
    *,
    root: Path | None = None,
    sidecar_paths: Sequence[Path] = (),
    verify_fn: Callable[[Path], Mapping[str, Any]] = verify_bench_ckpt,
) -> CheckpointInventoryReport:
    """Build a deterministic public-safe inventory report across sealed bundles."""
    bundles = tuple(
        audit_checkpoint_bundle(bundle_dir, root=root, verify_fn=verify_fn)
        for bundle_dir in bundle_dirs
    )
    sidecars = tuple(
        audit_sidecar_qualification(sidecar_path, root=root)
        for sidecar_path in sidecar_paths
    )

    verified_bundles = sum(1 for item in bundles if item.ok)
    failed_bundles = sum(1 for item in bundles if not item.ok)
    ready_count = sum(1 for item in bundles if item.readiness_status == "ready_for_abba")
    reseal_count = sum(1 for item in bundles if item.readiness_status == "reseal_recommended")
    ineligible_count = sum(1 for item in bundles if item.readiness_status == "ineligible_saturated")

    eligible_bundles = [item for item in bundles if item.ok and item.paired_eligible]
    unique_eligible_by_key: dict[str, CheckpointBundleRecord] = {}
    for item in eligible_bundles:
        dedup_key = item.checkpoint_sha256 or f"label:{item.bundle_label}"
        unique_eligible_by_key.setdefault(dedup_key, item)
    unique_eligible = list(unique_eligible_by_key.values())
    unique_verified_checkpoint_count = len(unique_eligible)
    duplicate_bundle_count = len(eligible_bundles) - unique_verified_checkpoint_count

    unique_task_ids = tuple(sorted({item.task_id for item in unique_eligible if item.task_id}))

    stage_counts: dict[str, int] = {"early": 0, "mid": 0, "deep": 0, "other": 0, "unknown": 0}
    for item in unique_eligible:
        stage_counts[item.stage_bucket] = stage_counts.get(item.stage_bucket, 0) + 1

    single_task_warning = bool(unique_eligible) and len(unique_task_ids) <= 1
    warnings: list[str] = []
    if single_task_warning:
        warnings.append("single_task_concentration")
    if unique_eligible:
        for bucket in ("early", "mid", "deep"):
            if stage_counts.get(bucket, 0) == 0:
                warnings.append(f"missing_{bucket}_stage")
    if any(not item.has_tool_schema_sha256 for item in unique_eligible):
        warnings.append("legacy_bundles_missing_tool_schema")
    if any(not item.has_frozen_judge_digest for item in unique_eligible):
        warnings.append("legacy_bundles_missing_frozen_judge")
    if ineligible_count > 0 or any(not item.paired_eligible for item in sidecars):
        warnings.append("saturated_baselines_excluded")

    return CheckpointInventoryReport(
        schema_version=CHECKPOINT_INVENTORY_SCHEMA_VERSION,
        total_bundles=len(bundles),
        verified_bundles=verified_bundles,
        failed_bundles=failed_bundles,
        unique_verified_checkpoint_count=unique_verified_checkpoint_count,
        duplicate_bundle_count=duplicate_bundle_count,
        ready_for_abba_count=ready_count,
        reseal_recommended_count=reseal_count,
        ineligible_saturated_count=ineligible_count,
        unique_task_ids=unique_task_ids,
        stage_counts=stage_counts,
        single_task_concentration_warning=single_task_warning,
        diversity_warnings=tuple(warnings),
        bundles=bundles,
        sidecar_qualifications=sidecars,
    )


def render_checkpoint_inventory_markdown(report: CheckpointInventoryReport) -> str:
    """Render a compact public-safe Markdown readiness matrix."""
    lines = [
        "# Benchmark Checkpoint Readiness Inventory",
        "",
        f"- Schema: `{report.schema_version}`",
        (
            f"- Bundles: `{report.total_bundles}` total (`{report.verified_bundles}` verified, "
            f"`{report.failed_bundles}` failed; `{report.unique_verified_checkpoint_count}` unique eligible checkpoints, "
            f"`{report.duplicate_bundle_count}` duplicate copies)"
        ),
        f"- Readiness: `{report.ready_for_abba_count}` ready_for_abba, `{report.reseal_recommended_count}` reseal_recommended, `{report.ineligible_saturated_count}` ineligible_saturated",
        f"- Eligible tasks: `{', '.join(report.unique_task_ids) or 'none'}`",
        f"- Stage counts (unique eligible): `early={report.stage_counts.get('early', 0)}`, `mid={report.stage_counts.get('mid', 0)}`, `deep={report.stage_counts.get('deep', 0)}`",
        f"- Warnings: `{', '.join(report.diversity_warnings) or 'none'}`",
        "",
        "## Sealed Bundles",
        "",
        "| Bundle | Task | Stage | Score | Readiness | Tool Schema | Frozen Judge | External Judge Assets | Upgrade Actions |",
        "| --- | --- | --- | ---: | --- | --- | --- | ---: | --- |",
    ]
    if not report.bundles:
        lines.append("| n/a | n/a | n/a | n/a | n/a | n/a | n/a | 0 | none |")
    for item in report.bundles:
        score_text = f"{item.score:g}" if item.score is not None else "n/a"
        tool_text = item.tool_schema_sha256[:12] if item.tool_schema_sha256 else "missing"
        judge_text = item.frozen_judge_digest[:12] if item.frozen_judge_digest else "missing"
        actions = ", ".join(item.upgrade_actions) or "none"
        lines.append(
            f"| `{item.bundle_label}` | `{item.task_id or 'n/a'}` | `{item.stage or 'n/a'}` | "
            f"{score_text} | `{item.readiness_status}` | `{tool_text}` | `{judge_text}` | "
            f"{item.external_judge_asset_count} | `{actions}` |"
        )

    if report.sidecar_qualifications:
        lines.extend(
            [
                "",
                "## Sidecar Baseline Qualifications",
                "",
                "| Label | Paired Eligible | Saturated | Score | Prior | Cases | Reason |",
                "| --- | --- | --- | ---: | ---: | --- | --- |",
            ]
        )
        for sidecar in report.sidecar_qualifications:
            score_text = f"{sidecar.total_score:g}" if sidecar.total_score is not None else "n/a"
            prior_text = f"{sidecar.prior_score:g}" if sidecar.prior_score is not None else "n/a"
            cases_text = (
                f"{sidecar.cases_ok:g}/{sidecar.cases_total:g}"
                if sidecar.cases_ok is not None and sidecar.cases_total is not None
                else "n/a"
            )
            lines.append(
                f"| `{sidecar.label}` | `{sidecar.paired_eligible}` | `{sidecar.saturated}` | "
                f"{score_text} | {prior_text} | `{cases_text}` | `{sidecar.ineligible_reason or 'none'}` |"
            )

    return "\n".join(lines).rstrip() + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only public-safe inventory and ABBA readiness audit for sealed bench_ckpt bundles.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Root directory to scan for sealed bench_ckpt bundles (checkpoint.json + components/).",
    )
    parser.add_argument(
        "--bundle",
        dest="bundles",
        action="append",
        type=Path,
        default=[],
        help="Explicit sealed bundle directory to audit (repeatable).",
    )
    parser.add_argument(
        "--qualification-json",
        dest="sidecars",
        action="append",
        type=Path,
        default=[],
        help="Optional sidecar baseline qualification JSON (e.g., grid.json) to check for saturation (repeatable).",
    )
    parser.add_argument(
        "--max-depth",
        type=int,
        default=3,
        help="Maximum directory depth under --root when discovering bundles (default: 3).",
    )
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="Output format (default: json).",
    )
    parser.add_argument(
        "--fail-on-unverified",
        action="store_true",
        help="Exit non-zero (2) if any bundle fails integrity or archive verification.",
    )
    parser.add_argument(
        "--fail-on-reseal-needed",
        action="store_true",
        help="Exit non-zero (3) if any verified eligible bundle requires resealing.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    bundle_dirs: list[Path] = []
    if args.root is not None:
        bundle_dirs.extend(discover_checkpoint_bundles(args.root, max_depth=args.max_depth))
    for explicit in args.bundles:
        resolved = explicit.resolve(strict=False)
        if resolved not in bundle_dirs:
            bundle_dirs.append(resolved)

    report = build_checkpoint_inventory(
        bundle_dirs,
        root=args.root,
        sidecar_paths=args.sidecars,
    )
    if args.format == "markdown":
        sys.stdout.write(render_checkpoint_inventory_markdown(report))
    else:
        sys.stdout.write(json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n")

    if args.fail_on_unverified and report.failed_bundles > 0:
        return 2
    if args.fail_on_reseal_needed and report.reseal_recommended_count > 0:
        return 3
    return 0


__all__ = [
    "CHECKPOINT_INVENTORY_SCHEMA_VERSION",
    "CheckpointBundleRecord",
    "CheckpointInventoryReport",
    "SidecarQualificationRecord",
    "audit_checkpoint_bundle",
    "audit_sidecar_qualification",
    "build_checkpoint_inventory",
    "classify_stage_bucket",
    "discover_checkpoint_bundles",
    "main",
    "render_checkpoint_inventory_markdown",
    "sanitize_public_error",
]


if __name__ == "__main__":
    raise SystemExit(main())

"""Deterministic 4-factor 8h/slot ABBA study-bundle manifest composer and integrity auditor.

Composes and validates resumable counterbalanced ABBA schedules across the four
single-factor meta-operators (``auto_fold``, ``stride``, ``session_retrieval``,
``turn_memory``) with strict scientific-integrity guards:
- exact 4-slot ``A1 -> B1 -> B2 -> A2`` counterbalancing per group;
- single-factor isolation (only the target factor varies across A vs. B while
  model, reasoning effort, checkpoint digest, tool-schema digest, frozen judge
  digest, and the three control factors remain pinned);
- >= 28,800s (8h) pure-active-compute floor per slot (strictly excluding quota
  wait, pause, retry backoff, and judge scoring) and 3D <5% control-plane
  overhead gates;
- strictly local authorized fixed subscriptions (``local_fixed_agy_gpt``) with
  ``billing_usd="unknown"`` (forbidding pay-per-token APIs and cloud compute).
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence


ABBA_STUDY_MANIFEST_SCHEMA_VERSION = "benchmark_abba_study_manifest_v0"
ABBA_FACTORS = ("auto_fold", "stride", "session_retrieval", "turn_memory")
ABBA_SLOT_SEQUENCE = (
    ("A1", "baseline"),
    ("B1", "treatment"),
    ("B2", "treatment"),
    ("A2", "baseline"),
)
ALLOWED_SUBSCRIPTION_POOLS = ("local_fixed_agy_gpt",)
ALLOWED_SLOT_STATUSES = ("planned", "running", "completed", "invalidated")
MIN_ACTIVE_COMPUTE_SECONDS = 28_800.0
CONTROL_PLANE_OVERHEAD_MAX_RATIO = 0.05

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _require_safe_id(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value.strip()):
        raise ValueError(f"{field_name} must be a valid safe identifier")
    return value.strip()


def _require_hex64(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value.strip()):
        raise ValueError(f"{field_name} must be a 64-character lowercase hex SHA-256")
    return value.strip()


def _optional_non_neg_finite(value: object, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite non-negative number or null")
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0.0:
        raise ValueError(f"{field_name} must be a finite non-negative number")
    return parsed


def _optional_finite(value: object, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number or null")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"{field_name} must be finite")
    return parsed


def _require_score_polarity(value: object) -> str:
    if value is None:
        return "higher_is_better"
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned in ("higher_is_better", "lower_is_better"):
            return cleaned
    raise ValueError("score_polarity must be 'higher_is_better' or 'lower_is_better'")


def _sanitize_pin_label(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._:-]+", "-", raw.strip().replace("/", "-")).strip("-._:")
    return _require_safe_id(cleaned[:128], "checkpoint_label")


@dataclass(frozen=True)
class CheckpointPin:
    checkpoint_label: str
    task_id: str
    stage: str
    checkpoint_sha256: str
    tool_schema_sha256: str
    frozen_judge_digest: str
    paired_eligible: bool = True
    score_polarity: str = "higher_is_better"

    def __post_init__(self) -> None:
        _require_safe_id(self.checkpoint_label, "checkpoint_label")
        _require_safe_id(self.task_id, "task_id")
        _require_safe_id(self.stage, "stage")
        _require_hex64(self.checkpoint_sha256, "checkpoint_sha256")
        _require_hex64(self.tool_schema_sha256, "tool_schema_sha256")
        _require_hex64(self.frozen_judge_digest, "frozen_judge_digest")
        if not isinstance(self.paired_eligible, bool):
            raise ValueError("paired_eligible must be a boolean")
        _require_score_polarity(self.score_polarity)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> CheckpointPin:
        if not isinstance(raw, Mapping):
            raise ValueError("Checkpoint pin must be an object")
        raw_label = raw.get("checkpoint_label")
        if raw_label is None and isinstance(raw.get("bundle_label"), str):
            label = _sanitize_pin_label(raw["bundle_label"])
        else:
            label = _require_safe_id(raw_label, "checkpoint_label")
        if "paired_eligible" in raw:
            raw_paired = raw["paired_eligible"]
            if not isinstance(raw_paired, bool):
                raise ValueError("paired_eligible must be a boolean")
            paired_eligible = raw_paired
        else:
            paired_eligible = True
        return cls(
            checkpoint_label=label,
            task_id=_require_safe_id(raw.get("task_id"), "task_id"),
            stage=_require_safe_id(raw.get("stage"), "stage"),
            checkpoint_sha256=_require_hex64(raw.get("checkpoint_sha256"), "checkpoint_sha256"),
            tool_schema_sha256=_require_hex64(raw.get("tool_schema_sha256"), "tool_schema_sha256"),
            frozen_judge_digest=_require_hex64(raw.get("frozen_judge_digest"), "frozen_judge_digest"),
            paired_eligible=paired_eligible,
            score_polarity=_require_score_polarity(raw.get("score_polarity")),
        )


def checkpoint_pins_from_inventory(inventory: Mapping[str, Any]) -> list[CheckpointPin]:
    """Extract deduplicated ready_for_abba CheckpointPins from a benchmark_checkpoint_inventory_v0 report."""
    if not isinstance(inventory, Mapping) or inventory.get("schema_version") != "benchmark_checkpoint_inventory_v0":
        raise ValueError("inventory must be a benchmark_checkpoint_inventory_v0 object")
    raw_bundles = inventory.get("bundles")
    if not isinstance(raw_bundles, list):
        raise ValueError("inventory 'bundles' must be a list")
    pins: list[CheckpointPin] = []
    seen_digests: set[str] = set()
    for item in raw_bundles:
        if not isinstance(item, Mapping):
            continue
        if (
            item.get("ok") is not True
            or item.get("paired_eligible") is not True
            or item.get("readiness_status") != "ready_for_abba"
        ):
            continue
        pin = CheckpointPin.from_mapping(item)
        if pin.checkpoint_sha256 in seen_digests:
            continue
        seen_digests.add(pin.checkpoint_sha256)
        pins.append(pin)
    if not pins:
        raise ValueError("inventory contains zero ready_for_abba paired-eligible checkpoints")
    return pins


@dataclass(frozen=True)
class FactorTreatmentSpec:
    factor: str
    baseline_value: str
    treatment_value: str
    control_factor_values: dict[str, str]

    def __post_init__(self) -> None:
        if self.factor not in ABBA_FACTORS:
            raise ValueError(f"Unsupported factor: {self.factor}; expected one of {ABBA_FACTORS}")
        if not isinstance(self.baseline_value, str) or not self.baseline_value.strip():
            raise ValueError("baseline_value must be a non-empty string")
        if not isinstance(self.treatment_value, str) or not self.treatment_value.strip():
            raise ValueError("treatment_value must be a non-empty string")
        if self.baseline_value.strip() == self.treatment_value.strip():
            raise ValueError("baseline_value and treatment_value must differ")
        expected_controls = set(ABBA_FACTORS) - {self.factor}
        actual_controls = set(self.control_factor_values.keys())
        if actual_controls != expected_controls:
            raise ValueError(
                f"control_factor_values must specify exactly {sorted(expected_controls)}; got {sorted(actual_controls)}"
            )
        for key, val in self.control_factor_values.items():
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"control_factor_values[{key}] must be a non-empty string")


@dataclass(frozen=True)
class AbbaSlotRecord:
    slot_id: str
    position: str
    arm: str
    factor_settings: dict[str, str]
    status: str = "planned"
    active_compute_seconds: float | None = None
    excluded_non_active_seconds: float | None = None
    score: float | None = None
    observed_tool_schema_sha256: str | None = None
    observed_frozen_judge_digest: str | None = None
    control_plane_wall_overhead_ratio: float | None = None
    control_plane_context_overhead_ratio: float | None = None
    control_plane_tool_overhead_ratio: float | None = None
    completed_at_epoch: float | None = None
    subscription_slot: str | None = None
    billing_usd: str = "unknown"

    def __post_init__(self) -> None:
        _require_safe_id(self.slot_id, "slot_id")
        valid_pairs = dict(ABBA_SLOT_SEQUENCE)
        if self.position not in valid_pairs:
            raise ValueError(f"Invalid ABBA slot position: {self.position}")
        if self.arm != valid_pairs[self.position]:
            raise ValueError(f"Position {self.position} requires arm={valid_pairs[self.position]}, got {self.arm}")
        if self.status not in ALLOWED_SLOT_STATUSES:
            raise ValueError(f"Invalid slot status: {self.status}")
        if set(self.factor_settings.keys()) != set(ABBA_FACTORS):
            raise ValueError(f"factor_settings must contain exactly {ABBA_FACTORS}")
        for key, val in self.factor_settings.items():
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"factor_settings[{key}] must be a non-empty string")
        _optional_non_neg_finite(self.active_compute_seconds, "active_compute_seconds")
        _optional_non_neg_finite(self.excluded_non_active_seconds, "excluded_non_active_seconds")
        _optional_finite(self.score, "score")
        if self.observed_tool_schema_sha256 is not None:
            _require_hex64(self.observed_tool_schema_sha256, "observed_tool_schema_sha256")
        if self.observed_frozen_judge_digest is not None:
            _require_hex64(self.observed_frozen_judge_digest, "observed_frozen_judge_digest")
        _optional_non_neg_finite(self.control_plane_wall_overhead_ratio, "control_plane_wall_overhead_ratio")
        _optional_non_neg_finite(self.control_plane_context_overhead_ratio, "control_plane_context_overhead_ratio")
        _optional_non_neg_finite(self.control_plane_tool_overhead_ratio, "control_plane_tool_overhead_ratio")
        _optional_non_neg_finite(self.completed_at_epoch, "completed_at_epoch")
        if self.billing_usd != "unknown":
            raise ValueError("billing_usd must remain 'unknown' for authorized fixed-subscription runs")

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "position": self.position,
            "arm": self.arm,
            "factor_settings": dict(sorted(self.factor_settings.items())),
            "status": self.status,
            "active_compute_seconds": self.active_compute_seconds,
            "excluded_non_active_seconds": self.excluded_non_active_seconds,
            "score": self.score,
            "observed_tool_schema_sha256": self.observed_tool_schema_sha256,
            "observed_frozen_judge_digest": self.observed_frozen_judge_digest,
            "control_plane_wall_overhead_ratio": self.control_plane_wall_overhead_ratio,
            "control_plane_context_overhead_ratio": self.control_plane_context_overhead_ratio,
            "control_plane_tool_overhead_ratio": self.control_plane_tool_overhead_ratio,
            "completed_at_epoch": self.completed_at_epoch,
            "subscription_slot": self.subscription_slot,
            "billing_usd": self.billing_usd,
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> AbbaSlotRecord:
        if not isinstance(raw, Mapping):
            raise ValueError("Slot record must be an object")
        raw_settings = raw.get("factor_settings")
        if not isinstance(raw_settings, Mapping):
            raise ValueError("factor_settings must be an object")
        factor_settings: dict[str, str] = {}
        for k, v in raw_settings.items():
            if not isinstance(k, str) or not k.strip():
                raise ValueError("factor_settings keys must be non-empty strings")
            if not isinstance(v, str) or not v.strip():
                raise ValueError(f"factor_settings[{k}] must be a non-empty string")
            factor_settings[k] = v
        return cls(
            slot_id=_require_safe_id(raw.get("slot_id"), "slot_id"),
            position=str(raw.get("position", "")),
            arm=str(raw.get("arm", "")),
            factor_settings=factor_settings,
            status=str(raw.get("status", "planned")),
            active_compute_seconds=_optional_non_neg_finite(
                raw.get("active_compute_seconds"), "active_compute_seconds"
            ),
            excluded_non_active_seconds=_optional_non_neg_finite(
                raw.get("excluded_non_active_seconds"), "excluded_non_active_seconds"
            ),
            score=_optional_finite(raw.get("score"), "score"),
            observed_tool_schema_sha256=(
                None
                if raw.get("observed_tool_schema_sha256") is None
                else _require_hex64(raw.get("observed_tool_schema_sha256"), "observed_tool_schema_sha256")
            ),
            observed_frozen_judge_digest=(
                None
                if raw.get("observed_frozen_judge_digest") is None
                else _require_hex64(raw.get("observed_frozen_judge_digest"), "observed_frozen_judge_digest")
            ),
            control_plane_wall_overhead_ratio=_optional_non_neg_finite(
                raw.get("control_plane_wall_overhead_ratio"), "control_plane_wall_overhead_ratio"
            ),
            control_plane_context_overhead_ratio=_optional_non_neg_finite(
                raw.get("control_plane_context_overhead_ratio"), "control_plane_context_overhead_ratio"
            ),
            control_plane_tool_overhead_ratio=_optional_non_neg_finite(
                raw.get("control_plane_tool_overhead_ratio"), "control_plane_tool_overhead_ratio"
            ),
            completed_at_epoch=_optional_non_neg_finite(raw.get("completed_at_epoch"), "completed_at_epoch"),
            subscription_slot=(
                None if raw.get("subscription_slot") is None else str(raw.get("subscription_slot"))
            ),
            billing_usd=str(raw.get("billing_usd", "unknown")),
        )


@dataclass(frozen=True)
class AbbaGroupManifest:
    group_id: str
    factor: str
    checkpoint_label: str
    task_id: str
    stage: str
    checkpoint_sha256: str
    tool_schema_sha256: str
    frozen_judge_digest: str
    model_id: str
    reasoning_effort: str
    min_active_compute_seconds: float
    baseline_value: str
    treatment_value: str
    slots: tuple[AbbaSlotRecord, ...]
    score_polarity: str = "higher_is_better"

    def __post_init__(self) -> None:
        _require_safe_id(self.group_id, "group_id")
        if self.factor not in ABBA_FACTORS:
            raise ValueError(f"Unsupported factor: {self.factor}")
        _require_safe_id(self.checkpoint_label, "checkpoint_label")
        _require_safe_id(self.task_id, "task_id")
        _require_safe_id(self.stage, "stage")
        _require_hex64(self.checkpoint_sha256, "checkpoint_sha256")
        _require_hex64(self.tool_schema_sha256, "tool_schema_sha256")
        _require_hex64(self.frozen_judge_digest, "frozen_judge_digest")
        _require_safe_id(self.model_id, "model_id")
        _require_safe_id(self.reasoning_effort, "reasoning_effort")
        _require_score_polarity(self.score_polarity)
        if (
            isinstance(self.min_active_compute_seconds, bool)
            or not math.isfinite(self.min_active_compute_seconds)
            or self.min_active_compute_seconds < MIN_ACTIVE_COMPUTE_SECONDS
        ):
            raise ValueError(
                f"min_active_compute_seconds must be >= {MIN_ACTIVE_COMPUTE_SECONDS} (8h)"
            )
        if len(self.slots) != 4:
            raise ValueError(f"Group {self.group_id} must define exactly 4 ABBA slots")
        expected_positions = [pos for pos, _ in ABBA_SLOT_SEQUENCE]
        actual_positions = [slot.position for slot in self.slots]
        if actual_positions != expected_positions:
            raise ValueError(
                f"Group {self.group_id} slot order must be {expected_positions}; got {actual_positions}"
            )
        # Single-factor isolation check across all 4 slots.
        control_keys = [f for f in ABBA_FACTORS if f != self.factor]
        baseline_controls = {k: self.slots[0].factor_settings[k] for k in control_keys}
        # Reuse FactorTreatmentSpec validation so JSON-restored groups enforce
        # the exact same non-empty and baseline != treatment invariant as new groups.
        FactorTreatmentSpec(
            factor=self.factor,
            baseline_value=self.baseline_value,
            treatment_value=self.treatment_value,
            control_factor_values=baseline_controls,
        )
        for slot in self.slots:
            expected_val = self.baseline_value if slot.arm == "baseline" else self.treatment_value
            if slot.factor_settings[self.factor] != expected_val:
                raise ValueError(
                    f"Group {self.group_id} slot {slot.slot_id} target factor {self.factor} must be {expected_val!r}"
                )
            for ctrl_key in control_keys:
                if slot.factor_settings[ctrl_key] != baseline_controls[ctrl_key]:
                    raise ValueError(
                        f"Single-factor isolation violated in {self.group_id}: control factor {ctrl_key} varies across slots"
                    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "factor": self.factor,
            "checkpoint_label": self.checkpoint_label,
            "task_id": self.task_id,
            "stage": self.stage,
            "checkpoint_sha256": self.checkpoint_sha256,
            "tool_schema_sha256": self.tool_schema_sha256,
            "frozen_judge_digest": self.frozen_judge_digest,
            "model_id": self.model_id,
            "reasoning_effort": self.reasoning_effort,
            "min_active_compute_seconds": self.min_active_compute_seconds,
            "baseline_value": self.baseline_value,
            "treatment_value": self.treatment_value,
            "score_polarity": self.score_polarity,
            "slots": [slot.to_dict() for slot in self.slots],
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> AbbaGroupManifest:
        if not isinstance(raw, Mapping):
            raise ValueError("Group manifest must be an object")
        raw_slots = raw.get("slots")
        if not isinstance(raw_slots, list):
            raise ValueError("Group manifest 'slots' must be a list")
        raw_factor = raw.get("factor")
        if not isinstance(raw_factor, str) or not raw_factor.strip():
            raise ValueError("factor must be a non-empty string")
        raw_baseline = raw.get("baseline_value")
        if not isinstance(raw_baseline, str) or not raw_baseline.strip():
            raise ValueError("baseline_value must be a non-empty string")
        raw_treatment = raw.get("treatment_value")
        if not isinstance(raw_treatment, str) or not raw_treatment.strip():
            raise ValueError("treatment_value must be a non-empty string")
        if "min_active_compute_seconds" in raw:
            raw_min_active = raw["min_active_compute_seconds"]
            if isinstance(raw_min_active, bool) or not isinstance(raw_min_active, (int, float)):
                raise ValueError("min_active_compute_seconds must be a finite number")
            min_active_val = float(raw_min_active)
        else:
            min_active_val = MIN_ACTIVE_COMPUTE_SECONDS
        return cls(
            group_id=_require_safe_id(raw.get("group_id"), "group_id"),
            factor=raw_factor,
            checkpoint_label=_require_safe_id(raw.get("checkpoint_label"), "checkpoint_label"),
            task_id=_require_safe_id(raw.get("task_id"), "task_id"),
            stage=_require_safe_id(raw.get("stage"), "stage"),
            checkpoint_sha256=_require_hex64(raw.get("checkpoint_sha256"), "checkpoint_sha256"),
            tool_schema_sha256=_require_hex64(raw.get("tool_schema_sha256"), "tool_schema_sha256"),
            frozen_judge_digest=_require_hex64(raw.get("frozen_judge_digest"), "frozen_judge_digest"),
            model_id=_require_safe_id(raw.get("model_id"), "model_id"),
            reasoning_effort=_require_safe_id(raw.get("reasoning_effort"), "reasoning_effort"),
            min_active_compute_seconds=min_active_val,
            baseline_value=raw_baseline,
            treatment_value=raw_treatment,
            slots=tuple(AbbaSlotRecord.from_mapping(item) for item in raw_slots),
            score_polarity=_require_score_polarity(raw.get("score_polarity")),
        )


@dataclass(frozen=True)
class AbbaStudyManifest:
    schema_version: str
    study_id: str
    subscription_pool: str
    billing_usd: str
    groups: tuple[AbbaGroupManifest, ...]

    def __post_init__(self) -> None:
        if self.schema_version != ABBA_STUDY_MANIFEST_SCHEMA_VERSION:
            raise ValueError(f"Unsupported schema_version: {self.schema_version}")
        _require_safe_id(self.study_id, "study_id")
        if self.subscription_pool not in ALLOWED_SUBSCRIPTION_POOLS:
            raise ValueError(
                f"Unauthorized subscription_pool {self.subscription_pool!r}; "
                f"only {ALLOWED_SUBSCRIPTION_POOLS} permitted (pay-per-token APIs and cloud compute forbidden)"
            )
        if self.billing_usd != "unknown":
            raise ValueError("billing_usd must remain 'unknown' for local fixed subscriptions")
        if not self.groups:
            raise ValueError("Study manifest must contain at least one ABBA group")
        seen_groups: set[str] = set()
        seen_slots: set[str] = set()
        for group in self.groups:
            if group.group_id in seen_groups:
                raise ValueError(f"Duplicate group_id: {group.group_id}")
            seen_groups.add(group.group_id)
            for slot in group.slots:
                if slot.slot_id in seen_slots:
                    raise ValueError(f"Duplicate slot_id: {slot.slot_id}")
                seen_slots.add(slot.slot_id)

    @property
    def manifest_sha256(self) -> str:
        return _canonical_sha256(self._core_dict())

    def _core_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "study_id": self.study_id,
            "subscription_pool": self.subscription_pool,
            "billing_usd": self.billing_usd,
            "groups": [group.to_dict() for group in self.groups],
        }

    def to_dict(self) -> dict[str, Any]:
        core = self._core_dict()
        core["manifest_sha256"] = _canonical_sha256(core)
        return core

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> AbbaStudyManifest:
        if not isinstance(raw, Mapping):
            raise ValueError("Study manifest must be an object")
        raw_groups = raw.get("groups")
        if not isinstance(raw_groups, list):
            raise ValueError("Study manifest 'groups' must be a list")
        return cls(
            schema_version=str(raw.get("schema_version", "")),
            study_id=_require_safe_id(raw.get("study_id"), "study_id"),
            subscription_pool=str(raw.get("subscription_pool", "")),
            billing_usd=str(raw.get("billing_usd", "unknown")),
            groups=tuple(AbbaGroupManifest.from_mapping(g) for g in raw_groups),
        )


def default_four_factor_specs() -> tuple[FactorTreatmentSpec, ...]:
    """Return canonical single-factor treatment definitions for all 4 ABBA factors."""
    defaults = {
        "auto_fold": "off",
        "stride": "fixed_default",
        "session_retrieval": "off",
        "turn_memory": "off",
    }
    treatments = {
        "auto_fold": "watermark_75pct",
        "stride": "adaptive_evidence_v3",
        "session_retrieval": "m4_bounded_cli",
        "turn_memory": "structured_durable",
    }
    specs: list[FactorTreatmentSpec] = []
    for factor in ABBA_FACTORS:
        controls = {k: v for k, v in defaults.items() if k != factor}
        specs.append(
            FactorTreatmentSpec(
                factor=factor,
                baseline_value=defaults[factor],
                treatment_value=treatments[factor],
                control_factor_values=controls,
            )
        )
    return tuple(specs)


def compose_abba_study_manifest(
    *,
    study_id: str,
    checkpoints: Sequence[CheckpointPin],
    model_id: str,
    reasoning_effort: str = "xhigh",
    factor_specs: Sequence[FactorTreatmentSpec] | None = None,
    min_active_compute_seconds: float = MIN_ACTIVE_COMPUTE_SECONDS,
    subscription_pool: str = "local_fixed_agy_gpt",
) -> AbbaStudyManifest:
    """Compose a counterbalanced single-factor ABBA study manifest across checkpoints x factors."""
    if not checkpoints:
        raise ValueError("At least one eligible checkpoint pin is required")
    for ckpt in checkpoints:
        if not ckpt.paired_eligible:
            raise ValueError(
                f"Ineligible/saturated checkpoint rejected from ABBA composition: {ckpt.checkpoint_label}"
            )
    specs = tuple(factor_specs) if factor_specs is not None else default_four_factor_specs()
    if not specs:
        raise ValueError("At least one FactorTreatmentSpec is required")

    groups: list[AbbaGroupManifest] = []
    for spec in specs:
        for ckpt in checkpoints:
            group_id = f"{spec.factor}__{ckpt.checkpoint_label}"
            slots: list[AbbaSlotRecord] = []
            for pos, arm in ABBA_SLOT_SEQUENCE:
                settings = dict(spec.control_factor_values)
                settings[spec.factor] = spec.baseline_value if arm == "baseline" else spec.treatment_value
                slots.append(
                    AbbaSlotRecord(
                        slot_id=f"{group_id}__{pos}",
                        position=pos,
                        arm=arm,
                        factor_settings=settings,
                    )
                )
            groups.append(
                AbbaGroupManifest(
                    group_id=group_id,
                    factor=spec.factor,
                    checkpoint_label=ckpt.checkpoint_label,
                    task_id=ckpt.task_id,
                    stage=ckpt.stage,
                    checkpoint_sha256=ckpt.checkpoint_sha256,
                    tool_schema_sha256=ckpt.tool_schema_sha256,
                    frozen_judge_digest=ckpt.frozen_judge_digest,
                    model_id=model_id,
                    reasoning_effort=reasoning_effort,
                    min_active_compute_seconds=min_active_compute_seconds,
                    baseline_value=spec.baseline_value,
                    treatment_value=spec.treatment_value,
                    slots=tuple(slots),
                    score_polarity=ckpt.score_polarity,
                )
            )
    return AbbaStudyManifest(
        schema_version=ABBA_STUDY_MANIFEST_SCHEMA_VERSION,
        study_id=study_id,
        subscription_pool=subscription_pool,
        billing_usd="unknown",
        groups=tuple(groups),
    )


@dataclass(frozen=True)
class AbbaStudyAuditReport:
    schema_version: str
    study_id: str
    manifest_sha256: str
    total_groups: int
    completed_groups: int
    total_slots: int
    completed_slots: int
    valid_completed_slots: int
    total_active_compute_hours: float
    target_active_compute_hours: float
    unique_task_ids: tuple[str, ...]
    single_task_concentration_warning: bool
    per_factor_completed_groups: dict[str, int]
    per_factor_total_groups: dict[str, int]
    violations: tuple[str, ...]
    ready_for_causal_report: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "study_id": self.study_id,
            "manifest_sha256": self.manifest_sha256,
            "total_groups": self.total_groups,
            "completed_groups": self.completed_groups,
            "total_slots": self.total_slots,
            "completed_slots": self.completed_slots,
            "valid_completed_slots": self.valid_completed_slots,
            "total_active_compute_hours": round(self.total_active_compute_hours, 4),
            "target_active_compute_hours": round(self.target_active_compute_hours, 4),
            "unique_task_ids": list(self.unique_task_ids),
            "single_task_concentration_warning": self.single_task_concentration_warning,
            "per_factor_completed_groups": dict(self.per_factor_completed_groups),
            "per_factor_total_groups": dict(self.per_factor_total_groups),
            "violations": list(self.violations),
            "ready_for_causal_report": self.ready_for_causal_report,
        }


def audit_abba_study_manifest(manifest: AbbaStudyManifest) -> AbbaStudyAuditReport:
    """Audit execution completeness, 8h active floors, pin fidelity, 3D <5% overhead, and ABBA ordering."""
    violations: list[str] = []
    total_slots = 0
    completed_slots = 0
    valid_completed_slots = 0
    completed_groups = 0
    total_active_seconds = 0.0
    target_active_seconds = 0.0
    per_factor_total: dict[str, int] = {f: 0 for f in ABBA_FACTORS}
    per_factor_completed: dict[str, int] = {f: 0 for f in ABBA_FACTORS}

    for group in manifest.groups:
        per_factor_total[group.factor] = per_factor_total.get(group.factor, 0) + 1
        group_valid_completed = 0
        completion_epochs: list[float] = []

        for slot in group.slots:
            total_slots += 1
            target_active_seconds += group.min_active_compute_seconds
            if slot.active_compute_seconds is not None:
                total_active_seconds += slot.active_compute_seconds

            if slot.status != "completed":
                continue

            completed_slots += 1
            slot_violations: list[str] = []
            if slot.active_compute_seconds is None or slot.active_compute_seconds < group.min_active_compute_seconds:
                slot_violations.append(f"{slot.slot_id}:under_active_hour_floor")
            if slot.observed_tool_schema_sha256 != group.tool_schema_sha256:
                slot_violations.append(f"{slot.slot_id}:tool_schema_mismatch")
            if slot.observed_frozen_judge_digest != group.frozen_judge_digest:
                slot_violations.append(f"{slot.slot_id}:frozen_judge_mismatch")
            if slot.score is None:
                slot_violations.append(f"{slot.slot_id}:missing_score")

            ratios = (
                slot.control_plane_wall_overhead_ratio,
                slot.control_plane_context_overhead_ratio,
                slot.control_plane_tool_overhead_ratio,
            )
            if any(r is None for r in ratios):
                slot_violations.append(f"{slot.slot_id}:missing_overhead_telemetry")
            elif any(r is not None and r >= CONTROL_PLANE_OVERHEAD_MAX_RATIO for r in ratios):
                slot_violations.append(f"{slot.slot_id}:control_plane_overhead_exceeded_5pct")

            if slot.completed_at_epoch is None:
                slot_violations.append(f"{slot.slot_id}:missing_completed_at_epoch")
            else:
                completion_epochs.append(slot.completed_at_epoch)

            if slot_violations:
                violations.extend(slot_violations)
            else:
                valid_completed_slots += 1
                group_valid_completed += 1

        order_ok = True
        if len(completion_epochs) >= 2 and any(
            completion_epochs[i] > completion_epochs[i + 1]
            for i in range(len(completion_epochs) - 1)
        ):
            order_ok = False
            violations.append(f"{group.group_id}:abba_order_violation")

        if group_valid_completed == 4 and order_ok:
            completed_groups += 1
            per_factor_completed[group.factor] = per_factor_completed.get(group.factor, 0) + 1

    unique_tasks = tuple(sorted({group.task_id for group in manifest.groups}))
    single_task_warning = len(unique_tasks) <= 1
    ready_for_causal = (completed_groups == len(manifest.groups)) and not violations

    return AbbaStudyAuditReport(
        schema_version=ABBA_STUDY_MANIFEST_SCHEMA_VERSION,
        study_id=manifest.study_id,
        manifest_sha256=manifest.manifest_sha256,
        total_groups=len(manifest.groups),
        completed_groups=completed_groups,
        total_slots=total_slots,
        completed_slots=completed_slots,
        valid_completed_slots=valid_completed_slots,
        total_active_compute_hours=total_active_seconds / 3600.0,
        target_active_compute_hours=target_active_seconds / 3600.0,
        unique_task_ids=unique_tasks,
        single_task_concentration_warning=single_task_warning,
        per_factor_completed_groups=per_factor_completed,
        per_factor_total_groups=per_factor_total,
        violations=tuple(violations),
        ready_for_causal_report=ready_for_causal,
    )


def export_abba_statistics_blocks(
    manifest: AbbaStudyManifest,
    *,
    benchmark_family: str = "checkpoint_abba",
    desktop_unchanged: bool = True,
) -> list[dict[str, Any]]:
    """Export valid completed ABBA groups as blocks compatible with abba_statistics.evaluate_abba_block."""
    audit = audit_abba_study_manifest(manifest)
    if audit.violations:
        raise ValueError(
            f"Cannot export statistics blocks while manifest has integrity violations: {list(audit.violations)}"
        )
    blocks: list[dict[str, Any]] = []
    for group in manifest.groups:
        if any(slot.status != "completed" for slot in group.slots):
            continue
        budget_policy = f"pure_active_ge_{int(round(group.min_active_compute_seconds))}s"
        blocks.append(
            {
                "block_id": group.group_id,
                "factor_name": group.factor,
                "benchmark_family": benchmark_family,
                "case_id": group.task_id,
                "signal_axis": group.stage,
                "score_polarity": group.score_polarity,
                "slots": [
                    {
                        "abba_position": slot.position,
                        "arm_id": f"{group.factor}:{group.baseline_value if slot.arm == 'baseline' else group.treatment_value}",
                        "factor_config": dict(sorted(slot.factor_settings.items())),
                        "checkpoint_sha256": group.checkpoint_sha256,
                        "model": group.model_id,
                        "reasoning_effort": group.reasoning_effort,
                        "budget_policy": budget_policy,
                        "frozen_judge_digest": slot.observed_frozen_judge_digest,
                        "tool_schema_sha256": slot.observed_tool_schema_sha256,
                        "compute_origin": "local_fixed_subscription",
                        "desktop_unchanged": bool(desktop_unchanged),
                        "active_compute_seconds": slot.active_compute_seconds,
                        "excluded_non_active_seconds": slot.excluded_non_active_seconds,
                        "score": slot.score,
                        "wall_overhead_ratio": slot.control_plane_wall_overhead_ratio,
                        "context_overhead_ratio": slot.control_plane_context_overhead_ratio,
                        "tool_overhead_ratio": slot.control_plane_tool_overhead_ratio,
                        "billing_usd": slot.billing_usd,
                    }
                    for slot in group.slots
                ],
            }
        )
    return blocks


def render_abba_study_audit_markdown(report: AbbaStudyAuditReport) -> str:
    lines = [
        "# ABBA Study Manifest Audit",
        "",
        f"- Study: `{report.study_id}` (`{report.manifest_sha256[:12]}`)",
        f"- Groups: `{report.completed_groups}/{report.total_groups}` complete",
        f"- Slots: `{report.valid_completed_slots}/{report.total_slots}` valid completed (`{report.completed_slots}` marked completed)",
        f"- Active compute: `{report.total_active_compute_hours:.2f}h / {report.target_active_compute_hours:.2f}h`",
        f"- Tasks: `{', '.join(report.unique_task_ids)}` (single-task warning: `{report.single_task_concentration_warning}`)",
        f"- Ready for causal report: `{report.ready_for_causal_report}`",
        "",
        "## Per-Factor Progress",
        "",
        "| Factor | Completed Groups | Total Groups |",
        "| --- | ---: | ---: |",
    ]
    for factor in ABBA_FACTORS:
        lines.append(
            f"| `{factor}` | {report.per_factor_completed_groups.get(factor, 0)} | "
            f"{report.per_factor_total_groups.get(factor, 0)} |"
        )
    if report.violations:
        lines.extend(["", "## Integrity Violations", ""])
        for item in report.violations:
            lines.append(f"- `{item}`")
    return "\n".join(lines).rstrip() + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compose and audit 4-factor 8h/slot ABBA study manifests.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    compose_p = sub.add_parser("compose", help="Compose an ABBA study manifest from checkpoint pins JSON.")
    compose_p.add_argument("--study-id", required=True)
    compose_p.add_argument("--checkpoints-json", type=Path, required=True)
    compose_p.add_argument("--model-id", required=True)
    compose_p.add_argument("--reasoning-effort", default="xhigh")

    audit_p = sub.add_parser("audit", help="Audit an existing ABBA study manifest JSON.")
    audit_p.add_argument("--manifest-json", type=Path, required=True)
    audit_p.add_argument("--format", choices=("json", "markdown"), default="json")
    audit_p.add_argument(
        "--fail-on-violations",
        action="store_true",
        help="Exit non-zero (2) if any integrity violation is detected.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "compose":
        raw = json.loads(args.checkpoints_json.read_text(encoding="utf-8"))
        if isinstance(raw, Mapping) and raw.get("schema_version") == "benchmark_checkpoint_inventory_v0":
            pins = checkpoint_pins_from_inventory(raw)
        elif isinstance(raw, list):
            pins = [CheckpointPin.from_mapping(item) for item in raw]
        else:
            raise ValueError(
                "checkpoints JSON must be a list of checkpoint pins or a benchmark_checkpoint_inventory_v0 object"
            )
        manifest = compose_abba_study_manifest(
            study_id=args.study_id,
            checkpoints=pins,
            model_id=args.model_id,
            reasoning_effort=args.reasoning_effort,
        )
        sys.stdout.write(json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n")
        return 0

    raw_manifest = json.loads(args.manifest_json.read_text(encoding="utf-8"))
    manifest = AbbaStudyManifest.from_mapping(raw_manifest)
    report = audit_abba_study_manifest(manifest)
    if args.format == "markdown":
        sys.stdout.write(render_abba_study_audit_markdown(report))
    else:
        sys.stdout.write(json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n")
    if args.fail_on_violations and report.violations:
        return 2
    return 0


__all__ = [
    "ABBA_FACTORS",
    "ABBA_SLOT_SEQUENCE",
    "ABBA_STUDY_MANIFEST_SCHEMA_VERSION",
    "ALLOWED_SUBSCRIPTION_POOLS",
    "CONTROL_PLANE_OVERHEAD_MAX_RATIO",
    "MIN_ACTIVE_COMPUTE_SECONDS",
    "AbbaGroupManifest",
    "AbbaSlotRecord",
    "AbbaStudyAuditReport",
    "AbbaStudyManifest",
    "CheckpointPin",
    "FactorTreatmentSpec",
    "audit_abba_study_manifest",
    "checkpoint_pins_from_inventory",
    "compose_abba_study_manifest",
    "default_four_factor_specs",
    "export_abba_statistics_blocks",
    "main",
    "render_abba_study_audit_markdown",
]


if __name__ == "__main__":
    raise SystemExit(main())

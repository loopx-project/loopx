"""Resumable active-clock execution interval ledger and TS-owned Auto Fold resume preflight.

Provides two pre-launch safeguards for multi-hour same-checkpoint ABBA ablations:
1. ``ActiveClockLedger``: crash-safe, append-only JSONL ledger recording strictly
   non-overlapping execution intervals across process restarts and quota pauses,
   plus exact turn retry-backoff splitting so transport retries are never silently
   counted as pure active compute.
2. ``verify_auto_fold_resume_readiness``: delegates directly to the canonical
   TypeScript ``semantic_unit_fold_settlement.ts`` owner via ``effect_runtime_result``
   (``turn_envelope`` / ``semantic_unit_fold_plan_projection``) and checks
   checkpoint-vs-resume tool-schema preservation before starting an Auto Fold slot.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any

from loopx.control_plane.quota.turn_envelope import (
    compute_covered_exploratory_digests,
    compute_semantic_unit_prefix_digest,
    plan_next_turn_semantic_unit_fold_projection,
)

LEDGER_SCHEMA_VERSION = "bench_active_clock_ledger_v0"
SUMMARY_SCHEMA_VERSION = "bench_active_clock_summary_v0"
AUTO_FOLD_PREFLIGHT_SCHEMA_VERSION = "bench_auto_fold_resume_preflight_v0"

FORMAL_SLOT_MIN_ACTIVE_SECONDS = 28800
DEFAULT_MAX_CONTROL_PLANE_OVERHEAD_RATIO = 0.05

EXECUTION_INTERVAL_KINDS: tuple[str, ...] = (
    "active_compute",
    "quota_wait",
    "pause",
    "retry_backoff",
    "judge_scoring",
    "control_plane",
)
EXCLUDED_NON_ACTIVE_KINDS: tuple[str, ...] = (
    "quota_wait",
    "pause",
    "retry_backoff",
    "judge_scoring",
)

_SAFE_EPOCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_PRIVATE_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[\s'\"=])(?:/Users/|/home/|/private/|/tmp/|file://|~/|[A-Za-z]:\\)"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"),
)
_FORBIDDEN_DETAIL_KEYS = frozenset(
    {"api_key", "authorization", "bearer", "cookie", "password", "secret", "token"}
)
_BARE_SHA256_A = "a" * 64
_BARE_SHA256_B = "b" * 64
_BARE_SHA256_C = "c" * 64
_BARE_SHA256_D = "d" * 64
_TOLERANCE_SECONDS = 1e-9


def validate_overhead_ratio(value: float) -> float:
    if type(value) not in (int, float) or not 0 < value <= 1:
        raise ValueError("max_overhead_ratio must be a finite ratio in (0, 1]")
    return float(value)


def _parse_ratio(text: str) -> float:
    try:
        ratio = validate_overhead_ratio(float(text))
        if Decimal(text) != Decimal(str(ratio)):
            raise ValueError("ratio would change when serialized")
        return ratio
    except (ValueError, InvalidOperation) as exc:
        raise argparse.ArgumentTypeError(f"expected a decimal ratio in (0, 1]: {exc}") from exc


def add_overhead_limit_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--max-overhead-ratio", type=_parse_ratio,
        help="Inclusive limit on each measured overhead share in (0, 1], e.g. 0.10 for 10%%. "
             "Omit for legacy strict <5%% comparisons.",
    )


def within_overhead_limit(part: float, total: float, limit: float) -> bool:
    """Compare decimal measurements and integer counters without rounding their quotient."""
    return Fraction(str(part)) <= Fraction(str(limit)) * Fraction(str(total))


def _require_non_negative_finite(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a non-negative finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{label} must be a non-negative finite number")
    return numeric


def _require_non_negative_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


def _require_positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _validate_public_safe_detail(value: Any, *, path: str = "detail") -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"{path} must be a mapping")
    cleaned: dict[str, Any] = {}
    for raw_key, item in value.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise ValueError(f"{path} keys must be non-empty strings")
        key = raw_key.strip()
        if key.lower() in _FORBIDDEN_DETAIL_KEYS:
            raise ValueError(f"{path}.{key} is a forbidden secret-like key")
        cleaned[key] = _validate_public_safe_value(item, path=f"{path}.{key}")
    return cleaned


def _validate_public_safe_value(value: Any, *, path: str) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} must be finite")
        return value
    if isinstance(value, str):
        for pattern in _PRIVATE_VALUE_PATTERNS:
            if pattern.search(value):
                raise ValueError(f"{path} contains disallowed private path or credential pattern")
        return value
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return [_validate_public_safe_value(elem, path=f"{path}[{idx}]") for idx, elem in enumerate(value)]
    if isinstance(value, Mapping):
        return _validate_public_safe_detail(value, path=path)
    raise ValueError(f"{path} must be JSON-serializable public-safe data")


@dataclass(frozen=True)
class IntervalRecord:
    """One closed, validated, public-safe execution interval persisted in JSONL."""

    seq: int
    kind: str
    start_s: float
    end_s: float
    epoch_id: str
    detail: dict[str, Any]
    unsplit_retry_count: int = 0

    @property
    def duration_s(self) -> float:
        return round(self.end_s - self.start_s, 6)

    def to_json_record(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": LEDGER_SCHEMA_VERSION,
            "seq": self.seq,
            "kind": self.kind,
            "start_s": self.start_s,
            "end_s": self.end_s,
            "epoch_id": self.epoch_id,
            "detail": self.detail,
        }
        if self.unsplit_retry_count > 0:
            payload["unsplit_retry_count"] = self.unsplit_retry_count
        return payload

    def to_execution_interval(self) -> dict[str, Any]:
        """Return interval shape directly consumable by ``ckpt_ablation.compute_active_compute_accounting``."""
        return {
            "kind": self.kind,
            "start_s": self.start_s,
            "end_s": self.end_s,
        }


def split_turn_interval_with_retries(
    turn_start_s: float,
    turn_end_s: float,
    retry_windows: Sequence[tuple[float, float]] = (),
    *,
    reported_retry_count: int | None = None,
) -> tuple[list[tuple[str, float, float]], int]:
    """Partition a single turn window into non-overlapping active_compute & retry_backoff slices.

    Returns ``(slices, unsplit_retry_count)`` where ``slices`` is a list of
    ``(kind, start_s, end_s)`` tuples conserving ``turn_end_s - turn_start_s``
    exactly. Fails closed on reversed, out-of-bounds, or overlapping retry windows.
    """
    start_s = _require_non_negative_finite(turn_start_s, "turn_start_s")
    end_s = _require_non_negative_finite(turn_end_s, "turn_end_s")
    if end_s < start_s:
        raise ValueError("turn_end_s must be >= turn_start_s")

    parsed_retries: list[tuple[float, float]] = []
    for idx, window in enumerate(retry_windows):
        if not isinstance(window, Sequence) or len(window) != 2:
            raise ValueError(f"retry_windows[{idx}] must be a (start_s, end_s) pair")
        r_start = _require_non_negative_finite(window[0], f"retry_windows[{idx}][0]")
        r_end = _require_non_negative_finite(window[1], f"retry_windows[{idx}][1]")
        if r_end < r_start:
            raise ValueError(f"retry_windows[{idx}] has end_s < start_s")
        if r_start < start_s - _TOLERANCE_SECONDS or r_end > end_s + _TOLERANCE_SECONDS:
            raise ValueError(f"retry_windows[{idx}] falls outside turn window [{start_s}, {end_s}]")
        parsed_retries.append((max(start_s, r_start), min(end_s, r_end)))

    parsed_retries.sort(key=lambda pair: (pair[0], pair[1]))
    for idx in range(1, len(parsed_retries)):
        prev_end = parsed_retries[idx - 1][1]
        cur_start = parsed_retries[idx][0]
        if cur_start < prev_end - _TOLERANCE_SECONDS:
            raise ValueError("retry_windows must be non-overlapping")

    unsplit_retry_count = 0
    if reported_retry_count is not None:
        reported = _require_non_negative_int(reported_retry_count, "reported_retry_count")
        if reported > len(parsed_retries):
            unsplit_retry_count = reported - len(parsed_retries)

    slices: list[tuple[str, float, float]] = []
    cursor = start_s
    for r_start, r_end in parsed_retries:
        if r_start > cursor + _TOLERANCE_SECONDS:
            slices.append(("active_compute", round(cursor, 6), round(r_start, 6)))
        if r_end > r_start + _TOLERANCE_SECONDS:
            slices.append(("retry_backoff", round(r_start, 6), round(r_end, 6)))
        cursor = max(cursor, r_end)

    if end_s > cursor + _TOLERANCE_SECONDS or not slices:
        slices.append(("active_compute", round(cursor, 6), round(end_s, 6)))

    return slices, unsplit_retry_count


def _parse_ledger_record(raw_line: str, *, expected_seq: int, prev_end_s: float) -> IntervalRecord:
    try:
        obj = json.loads(raw_line)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Corrupt ledger JSONL at seq {expected_seq}") from exc
    if not isinstance(obj, dict):
        raise ValueError(f"Ledger line at seq {expected_seq} must be a JSON object")
    if obj.get("schema_version") != LEDGER_SCHEMA_VERSION:
        raise ValueError(f"Unsupported ledger schema_version at seq {expected_seq}: {obj.get('schema_version')!r}")
    seq = obj.get("seq")
    if isinstance(seq, bool) or seq != expected_seq:
        raise ValueError(f"Ledger seq mismatch: expected {expected_seq}, got {seq!r}")
    kind = obj.get("kind")
    if kind not in EXECUTION_INTERVAL_KINDS:
        raise ValueError(f"Unknown interval kind at seq {expected_seq}: {kind!r}")
    start_s = _require_non_negative_finite(obj.get("start_s"), f"ledger[{expected_seq}].start_s")
    end_s = _require_non_negative_finite(obj.get("end_s"), f"ledger[{expected_seq}].end_s")
    if end_s < start_s:
        raise ValueError(f"Ledger interval {expected_seq} has end_s < start_s")
    if prev_end_s >= 0.0 and start_s < prev_end_s - _TOLERANCE_SECONDS:
        raise ValueError(f"Ledger interval {expected_seq} overlaps previous interval end {prev_end_s}")
    epoch_id = obj.get("epoch_id")
    if not isinstance(epoch_id, str) or not _SAFE_EPOCH_RE.fullmatch(epoch_id):
        raise ValueError(f"Invalid epoch_id at seq {expected_seq}: {epoch_id!r}")
    detail = _validate_public_safe_detail(obj.get("detail", {}), path=f"ledger[{expected_seq}].detail")
    unsplit_raw = obj.get("unsplit_retry_count", 0)
    unsplit = _require_non_negative_int(unsplit_raw, f"ledger[{expected_seq}].unsplit_retry_count")
    return IntervalRecord(
        seq=seq,
        kind=str(kind),
        start_s=start_s,
        end_s=end_s,
        epoch_id=epoch_id,
        detail=detail,
        unsplit_retry_count=unsplit,
    )


class ActiveClockLedger:
    """Crash-safe, resumable append-only execution interval ledger for long-horizon ABBA slots."""

    def __init__(self, path: Path, *, epoch_id: str = "epoch-1", records: Sequence[IntervalRecord] = ()) -> None:
        if not isinstance(epoch_id, str) or not _SAFE_EPOCH_RE.fullmatch(epoch_id):
            raise ValueError(f"Invalid epoch_id: {epoch_id!r}")
        self.path = Path(path)
        self.epoch_id = epoch_id
        self._records: list[IntervalRecord] = list(records)
        self._open_kind: str | None = None
        self._open_start_s: float | None = None
        self._open_detail: dict[str, Any] = {}
        self._open_mono_anchor: float | None = None

    @classmethod
    def open(cls, path: Path, *, epoch_id: str = "epoch-1") -> ActiveClockLedger:
        """Open an existing ledger (validating every persisted interval) or create a fresh one."""
        ledger_path = Path(path)
        records: list[IntervalRecord] = []
        if ledger_path.exists():
            if not ledger_path.is_file():
                raise ValueError("Ledger path exists and is not a regular file")
            raw_lines = ledger_path.read_text(encoding="utf-8").splitlines()
            prev_end_s = -1.0
            for raw_line in raw_lines:
                stripped = raw_line.strip()
                if not stripped:
                    continue
                record = _parse_ledger_record(
                    stripped,
                    expected_seq=len(records),
                    prev_end_s=prev_end_s,
                )
                records.append(record)
                prev_end_s = max(prev_end_s, record.end_s)
        return cls(ledger_path, epoch_id=epoch_id, records=records)

    @property
    def records(self) -> tuple[IntervalRecord, ...]:
        return tuple(self._records)

    @property
    def last_end_s(self) -> float:
        return self._records[-1].end_s if self._records else 0.0

    @property
    def open_kind(self) -> str | None:
        return self._open_kind

    def _next_timestamp(self, at_s: float | None) -> float:
        if at_s is not None:
            return round(_require_non_negative_finite(at_s, "at_s"), 6)
        now_mono = time.monotonic()
        if self._open_start_s is not None and self._open_mono_anchor is not None:
            elapsed = max(0.0, now_mono - self._open_mono_anchor)
            return round(self._open_start_s + elapsed, 6)
        return round(self.last_end_s, 6)

    def _persist_record(self, record: IntervalRecord) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        prefix = ""
        if self.path.exists() and self.path.stat().st_size > 0:
            with self.path.open("rb") as probe:
                probe.seek(-1, os.SEEK_END)
                if probe.read(1) != b"\n":
                    prefix = "\n"
        encoded = prefix + json.dumps(record.to_json_record(), sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n"
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        self._records.append(record)

    def begin(
        self,
        kind: str,
        *,
        at_s: float | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> float:
        """Start tracking a new execution interval."""
        if self._open_kind is not None:
            raise ValueError(f"Interval {self._open_kind!r} is already open; call transition() or end() first")
        if kind not in EXECUTION_INTERVAL_KINDS:
            raise ValueError(f"Unknown interval kind: {kind!r}")
        start_s = self._next_timestamp(at_s)
        if self._records and start_s < self.last_end_s - _TOLERANCE_SECONDS:
            raise ValueError(f"New interval start_s={start_s} overlaps prior end_s={self.last_end_s}")
        validated_detail = _validate_public_safe_detail(detail)
        clamped_start_s = max(start_s, self.last_end_s)
        self._open_kind = kind
        self._open_start_s = clamped_start_s
        self._open_detail = validated_detail
        self._open_mono_anchor = time.monotonic()
        return self._open_start_s

    def end(
        self,
        *,
        at_s: float | None = None,
        detail: Mapping[str, Any] | None = None,
        unsplit_retry_count: int = 0,
    ) -> IntervalRecord:
        """Close and durably persist the currently open interval."""
        if self._open_kind is None or self._open_start_s is None:
            raise ValueError("No open execution interval to end")
        end_s = self._next_timestamp(at_s)
        if end_s < self._open_start_s - _TOLERANCE_SECONDS:
            raise ValueError(f"Interval end_s={end_s} is earlier than start_s={self._open_start_s}")
        merged_detail = dict(self._open_detail)
        if detail is not None:
            merged_detail.update(_validate_public_safe_detail(detail))
        unsplit = _require_non_negative_int(unsplit_retry_count, "unsplit_retry_count")
        record = IntervalRecord(
            seq=len(self._records),
            kind=self._open_kind,
            start_s=round(self._open_start_s, 6),
            end_s=round(max(end_s, self._open_start_s), 6),
            epoch_id=self.epoch_id,
            detail=merged_detail,
            unsplit_retry_count=unsplit,
        )
        self._persist_record(record)
        self._open_kind = None
        self._open_start_s = None
        self._open_detail = {}
        self._open_mono_anchor = None
        return record

    def transition(
        self,
        next_kind: str,
        *,
        at_s: float | None = None,
        end_detail: Mapping[str, Any] | None = None,
        next_detail: Mapping[str, Any] | None = None,
        unsplit_retry_count: int = 0,
    ) -> IntervalRecord:
        """Close the active interval and immediately open ``next_kind`` at the exact boundary."""
        if self._open_kind is None or self._open_start_s is None:
            raise ValueError("No open execution interval to end")
        if next_kind not in EXECUTION_INTERVAL_KINDS:
            raise ValueError(f"Unknown interval kind: {next_kind!r}")
        boundary_s = self._next_timestamp(at_s)
        if boundary_s < self._open_start_s - _TOLERANCE_SECONDS:
            raise ValueError(f"Interval end_s={boundary_s} is earlier than start_s={self._open_start_s}")
        validated_end_detail = _validate_public_safe_detail(end_detail) if end_detail is not None else None
        validated_next_detail = _validate_public_safe_detail(next_detail)
        validated_unsplit = _require_non_negative_int(unsplit_retry_count, "unsplit_retry_count")
        closed = self.end(
            at_s=boundary_s,
            detail=validated_end_detail,
            unsplit_retry_count=validated_unsplit,
        )
        self.begin(next_kind, at_s=closed.end_s, detail=validated_next_detail)
        return closed

    def append_interval(
        self,
        kind: str,
        start_s: float,
        end_s: float,
        *,
        epoch_id: str | None = None,
        detail: Mapping[str, Any] | None = None,
        unsplit_retry_count: int = 0,
    ) -> IntervalRecord:
        """Append an already-closed interval directly (fails closed if a live span is open)."""
        if self._open_kind is not None:
            raise ValueError(f"Cannot append closed interval while {self._open_kind!r} is open")
        if kind not in EXECUTION_INTERVAL_KINDS:
            raise ValueError(f"Unknown interval kind: {kind!r}")
        start_val = round(_require_non_negative_finite(start_s, "start_s"), 6)
        end_val = round(_require_non_negative_finite(end_s, "end_s"), 6)
        if end_val < start_val:
            raise ValueError(f"Interval end_s={end_val} < start_s={start_val}")
        if self._records and start_val < self.last_end_s - _TOLERANCE_SECONDS:
            raise ValueError(f"Interval start_s={start_val} overlaps prior end_s={self.last_end_s}")
        resolved_epoch = self.epoch_id if epoch_id is None else epoch_id
        if not isinstance(resolved_epoch, str) or not _SAFE_EPOCH_RE.fullmatch(resolved_epoch):
            raise ValueError(f"Invalid epoch_id: {resolved_epoch!r}")
        record = IntervalRecord(
            seq=len(self._records),
            kind=kind,
            start_s=max(start_val, self.last_end_s) if self._records else start_val,
            end_s=max(end_val, start_val),
            epoch_id=resolved_epoch,
            detail=_validate_public_safe_detail(detail),
            unsplit_retry_count=_require_non_negative_int(unsplit_retry_count, "unsplit_retry_count"),
        )
        self._persist_record(record)
        return record

    def record_turn_with_retry_slices(
        self,
        turn_start_s: float,
        turn_end_s: float,
        retry_windows: Sequence[tuple[float, float]] = (),
        *,
        reported_retry_count: int | None = None,
        epoch_id: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> list[IntervalRecord]:
        """Split one turn into non-overlapping active_compute and retry_backoff ledger entries."""
        if self._open_kind is not None:
            raise ValueError(f"Cannot record turn slices while {self._open_kind!r} is open")
        slices, unsplit = split_turn_interval_with_retries(
            turn_start_s,
            turn_end_s,
            retry_windows,
            reported_retry_count=reported_retry_count,
        )
        if self._records and slices[0][1] < self.last_end_s - _TOLERANCE_SECONDS:
            raise ValueError(f"Turn start_s={slices[0][1]} overlaps prior end_s={self.last_end_s}")
        base_detail = _validate_public_safe_detail(detail)
        created: list[IntervalRecord] = []
        for idx, (kind, s_start, s_end) in enumerate(slices):
            # Record known unsplit retries on the first persisted slice (and 0 on
            # subsequent slices of the same turn) so any crash-truncated prefix
            # that adds active time still preserves the unsplit-retry failure.
            slice_unsplit = unsplit if idx == 0 else 0
            created.append(
                self.append_interval(
                    kind,
                    s_start,
                    s_end,
                    epoch_id=epoch_id,
                    detail=base_detail,
                    unsplit_retry_count=slice_unsplit,
                )
            )
        return created

    def export_execution_intervals(self) -> list[dict[str, Any]]:
        """Export closed intervals for ``ckpt_ablation.compute_active_compute_accounting``."""
        return [record.to_execution_interval() for record in self._records]

    def summarize(
        self,
        *,
        min_active_compute_seconds: int = FORMAL_SLOT_MIN_ACTIVE_SECONDS,
        control_plane_tool_calls: int | None = None,
        total_tool_calls: int | None = None,
        control_plane_context_tokens: int | None = None,
        total_context_tokens: int | None = None,
        max_overhead_ratio: float | None = None,
    ) -> dict[str, Any]:
        """Compute verified active compute, remaining 8h budget, and 3D control-plane overhead."""
        min_active = _require_non_negative_int(min_active_compute_seconds, "min_active_compute_seconds")
        max_ratio = (
            DEFAULT_MAX_CONTROL_PLANE_OVERHEAD_RATIO if max_overhead_ratio is None
            else validate_overhead_ratio(max_overhead_ratio)
        )

        # A float subtraction per interval can accumulate whole microseconds
        # across restarts. Keep the original arithmetic for frozen summaries.
        totals: dict[str, float] = {kind: 0.0 for kind in EXECUTION_INTERVAL_KINDS}
        exact: dict[str, Fraction] = {}
        epochs: list[str] = []
        unsplit_retries = 0
        for record in self._records:
            if max_overhead_ratio is None:
                totals[record.kind] += record.end_s - record.start_s
            else:
                duration = Fraction(str(record.end_s)) - Fraction(str(record.start_s))
                exact[record.kind] = exact.get(record.kind, Fraction()) + duration
            unsplit_retries += record.unsplit_retry_count
            if record.epoch_id not in epochs:
                epochs.append(record.epoch_id)

        totals.update({kind: float(round(value, 6)) for kind, value in exact.items()})
        active_s = round(totals["active_compute"], 6)
        wait_s = round(totals["quota_wait"], 6)
        pause_s = round(totals["pause"], 6)
        retry_s = round(totals["retry_backoff"], 6)
        judge_s = round(totals["judge_scoring"], 6)
        ctrl_s = round(totals["control_plane"], 6)
        excluded_s = round(wait_s + pause_s + retry_s + judge_s, 6)
        total_accounted_s = round(active_s + ctrl_s + excluded_s, 6)
        remaining_s = round(max(0.0, float(min_active) - active_s), 6)

        open_span_active = self._open_kind is not None
        retry_splitting_verified = unsplit_retries == 0
        active_compute_verified = (not open_span_active) and retry_splitting_verified and len(self._records) > 0
        active_budget_met = active_compute_verified and active_s >= float(min_active)

        def dimension(part: float | None, total: float | None) -> dict[str, Any]:
            # Compare before rounding. Missing measurements have no verdict.
            ratio = within = None
            if part is not None and total:
                ratio = part / float(total)
                within = (
                    ratio < max_ratio if max_overhead_ratio is None
                    else within_overhead_limit(part, total, max_ratio)
                )
            return {
                "numerator": part,
                "denominator": round(total, 6) if total is not None else None,
                "ratio": round(ratio, 6) if ratio is not None else None,
                "within_limit": within,
            }

        def counters(metric: str, part: int | None, total: int | None) -> dict[str, Any]:
            if part is not None:
                _require_non_negative_int(part, f"control_plane_{metric}")
            if total is not None:
                _require_non_negative_int(total, f"total_{metric}")
            if part is not None and total is not None and part > total:
                raise ValueError(f"control_plane_{metric} cannot exceed total_{metric}")
            return dimension(part, total)

        # Explicit limits compare ledger microseconds. Binary addition can
        # otherwise turn an exact boundary into a breach before comparison.
        wall_s = active_s + ctrl_s
        if max_overhead_ratio is not None:
            wall_s = round(wall_s, 6)
        dimensions = {
            "wall_seconds": dimension(ctrl_s, wall_s if active_s > 0 else None),
            "tool_calls": counters("tool_calls", control_plane_tool_calls, total_tool_calls),
            "context_tokens": counters("context_tokens", control_plane_context_tokens, total_context_tokens),
        }
        verdicts = [dim["within_limit"] for dim in dimensions.values()]
        all_dims_known = None not in verdicts
        all_dims_within = False if False in verdicts else (True if all_dims_known else None)

        return {
            "schema_version": SUMMARY_SCHEMA_VERSION,
            "source": "execution_intervals",
            "record_count": len(self._records),
            "epochs": epochs,
            "open_span_active": open_span_active,
            "active_compute_verified": active_compute_verified,
            "retry_splitting_verified": retry_splitting_verified,
            "unsplit_retry_count": unsplit_retries,
            "active_compute_seconds": active_s,
            "control_plane_seconds": ctrl_s,
            "excluded_wait_seconds": wait_s,
            "excluded_pause_seconds": pause_s,
            "excluded_retry_seconds": retry_s,
            "excluded_judge_seconds": judge_s,
            "excluded_non_active_seconds": excluded_s,
            "total_accounted_seconds": total_accounted_s,
            "min_active_compute_seconds": min_active,
            "remaining_active_seconds": remaining_s,
            "active_budget_met": active_budget_met,
            "control_plane_overhead": {
                "max_overhead_ratio": max_ratio,
                **({"overhead_comparison": "<="} if max_overhead_ratio is not None else {}),
                **dimensions,
                "all_dimensions_measured": all_dims_known,
                "all_dimensions_within_limit": all_dims_within,
            },
        }


def verify_auto_fold_resume_readiness(
    *,
    occupied_tokens: int,
    context_window: int,
    high_watermark_ratio: float | None = 0.75,
    high_watermark_tokens: int | None = None,
    anchor_committed: bool = True,
    trust_level: str = "tool",
    checkpoint_tool_flags: Mapping[str, bool] | None = None,
    resume_tool_flags: Mapping[str, bool] | None = None,
    host_id: str = "codex-app-server",
    supported_capabilities: Sequence[str] = ("in_tree_span_fold",),
    session_action: str = "resume",
    surface_op: str = "replace",
    before_turn_id: str = "turn-anchor-0001",
) -> dict[str, Any]:
    """Query the canonical TypeScript Auto Fold owner + verify tool-schema preservation.

    Delegates projection directly to ``loopx/control_plane/turn_driver/semantic_unit_fold_settlement.ts``
    via ``effect_runtime_result("turn_envelope", "semantic_unit_fold_plan_projection", ...)``.
    Surfaces tool-schema stripping (e.g. disabling ``shell_tool`` / ``unified_exec`` on resume,
    which drops context occupancy below the 75% high watermark) as an explicit fail-closed
    preflight check before launching multi-hour ABBA Auto Fold slots.
    """
    occupied = _require_positive_int(occupied_tokens, "occupied_tokens")
    window = _require_positive_int(context_window, "context_window")
    if high_watermark_ratio is None and high_watermark_tokens is None:
        raise ValueError("At least one of high_watermark_ratio or high_watermark_tokens must be set")

    fold_cfg: dict[str, Any] = {
        "enabled": True,
        "replace_exploratory_context": True,
        "tokenizer_encoding": "o200k_base",
        "surface_op": surface_op,
    }
    effective_watermark_tokens: int | None = None
    if high_watermark_ratio is not None:
        ratio_val = _require_non_negative_finite(high_watermark_ratio, "high_watermark_ratio")
        if ratio_val <= 0.0 or ratio_val > 1.0:
            raise ValueError("high_watermark_ratio must be in (0, 1]")
        fold_cfg["high_watermark_ratio"] = ratio_val
        effective_watermark_tokens = math.ceil(window * ratio_val)
    if high_watermark_tokens is not None:
        tokens_val = _require_positive_int(high_watermark_tokens, "high_watermark_tokens")
        fold_cfg["high_watermark_tokens"] = tokens_val
        effective_watermark_tokens = (
            max(effective_watermark_tokens, tokens_val)
            if effective_watermark_tokens is not None
            else tokens_val
        )

    tool_schema_preserved: bool | None = None
    stripped_keys: list[str] = []
    if checkpoint_tool_flags is not None or resume_tool_flags is not None:
        if checkpoint_tool_flags is None or resume_tool_flags is None:
            raise ValueError("checkpoint_tool_flags and resume_tool_flags must both be provided when checking tools")
        if not isinstance(checkpoint_tool_flags, Mapping) or not isinstance(resume_tool_flags, Mapping):
            raise ValueError(
                "checkpoint_tool_flags and resume_tool_flags must be JSON objects mapping tool names to booleans"
            )
        for label, flags in (
            ("checkpoint_tool_flags", checkpoint_tool_flags),
            ("resume_tool_flags", resume_tool_flags),
        ):
            for key, val in sorted(flags.items()):
                if not isinstance(key, str) or not key.strip():
                    raise ValueError("tool flag keys must be non-empty strings")
                if not isinstance(val, bool):
                    raise ValueError(
                        f"{label}[{key!r}] must be a boolean (got {type(val).__name__}: {val!r})"
                    )
        for key, was_enabled in sorted(checkpoint_tool_flags.items()):
            if was_enabled and not resume_tool_flags.get(key, False):
                stripped_keys.append(key)
        tool_schema_preserved = len(stripped_keys) == 0

    goal_id = "bench-auto-fold-preflight"
    agent_id = "bench-preflight-agent"
    context_epoch = "epoch-preflight-1"
    todo_id = "todo-preflight-fold"
    request_payload: dict[str, Any] = {
        "goal_id": goal_id,
        "agent_id": agent_id,
        "context_epoch": context_epoch,
    }

    digest_res = compute_semantic_unit_prefix_digest(
        request=request_payload,
        goal_id=goal_id,
        agent_id=agent_id,
        context_epoch=context_epoch,
        fold_cfg=fold_cfg,
        ignore_exploratory_todo_id=todo_id,
    )
    prefix_digest = str(digest_res["prefix_digest"])
    covered_res = compute_covered_exploratory_digests(
        recorded_baseline=None,
        request=request_payload,
        todo_id=todo_id,
    )
    covered_digests = list(covered_res.get("covered_exploratory_digests") or [])

    reclaim_bounds: dict[str, Any] | None = None
    if anchor_committed:
        reclaim_bounds = {
            "before_turn_id": before_turn_id,
            "native_session_sha256": _BARE_SHA256_A,
            "native_input_sha256": _BARE_SHA256_B,
            "context_tokens": occupied,
            "context_window": window,
        }

    latest_fold: dict[str, Any] = {
        "schema_version": "semantic_unit_fold_swap_v0",
        "operator": "FoldToReceipt",
        "status": "committed" if anchor_committed else "pending",
        "trust_level": trust_level,
        "todo_id": todo_id,
        "turn_instance_id": "turn-preflight-0",
        "context_epoch": context_epoch,
        "prefix_digest": prefix_digest,
        "reclaim_range": [0, 1],
        "receipt_mu": {
            "todo_id": todo_id,
            "completion_receipt_id": "rcpt-preflight-1",
            "source_ref": "preflight/source.json",
            "failure_facts": [],
            "open_obligations": [],
        },
        "receipt_sha256": _BARE_SHA256_C,
        "replacement_text": "[Semantic-Unit Fold Receipt mu | trust=tool]",
        "preserved_failure_facts": [],
        "preserved_open_obligations": [],
        "covered_exploratory_digests": covered_digests,
        "history_erasure_mode": "in_session_surface_replace",
    }
    if reclaim_bounds is not None:
        latest_fold["reclaim_bounds"] = reclaim_bounds

    projection = plan_next_turn_semantic_unit_fold_projection(
        request=request_payload,
        latest_fold=latest_fold,
        fold_cfg=fold_cfg,
        goal_id=goal_id,
        agent_id=agent_id,
        context_epoch=context_epoch,
        host_id=host_id,
        supported_capabilities=list(supported_capabilities),
        iteration_context="resume",
        session_action=session_action,
        surface_op=surface_op,
    )

    ts_decision = str(projection.get("decision") or "unknown")
    ts_passed = ts_decision in {"committed", "evaluate_prompt_gate"}
    raw_fold_obj = projection.get("projected_fold") if ts_passed else projection.get("fold_payload")
    fold_payload = raw_fold_obj if isinstance(raw_fold_obj, Mapping) else {}
    ts_fallback_reason = fold_payload.get("fallback_reason")
    ts_history_erasure_mode = fold_payload.get("history_erasure_mode")
    ts_operator = fold_payload.get("operator")

    occupancy_ratio = round(occupied / float(window), 6)
    ready = ts_passed and (tool_schema_preserved is not False)
    blocking_reasons: list[str] = []
    if not ts_passed:
        blocking_reasons.append(str(ts_fallback_reason or f"ts_decision:{ts_decision}"))
    if tool_schema_preserved is False:
        blocking_reasons.append(f"tool_schema_stripped:{','.join(stripped_keys)}")

    return {
        "schema_version": AUTO_FOLD_PREFLIGHT_SCHEMA_VERSION,
        "ts_owner": "loopx/control_plane/turn_driver/semantic_unit_fold_settlement.ts",
        "ts_operation": "semantic_unit_fold_plan_projection",
        "occupied_tokens": occupied,
        "context_window": window,
        "occupancy_ratio": occupancy_ratio,
        "effective_watermark_tokens": effective_watermark_tokens,
        "high_watermark_ratio": high_watermark_ratio,
        "high_watermark_tokens": high_watermark_tokens,
        "anchor_committed": anchor_committed,
        "trust_level": trust_level,
        "tool_schema_preserved": tool_schema_preserved,
        "tool_schema_stripped_keys": stripped_keys,
        "ts_decision": ts_decision,
        "ts_operator": ts_operator,
        "ts_fallback_reason": ts_fallback_reason,
        "ts_history_erasure_mode": ts_history_erasure_mode,
        "ready_for_auto_fold_ablation": ready,
        "blocking_reasons": blocking_reasons,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect resumable ABBA active-clock interval ledgers and TS-owned Auto Fold resume readiness."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_sum = sub.add_parser("summarize", help="Validate and summarize a JSONL active-clock ledger.")
    add_overhead_limit_argument(p_sum)
    p_sum.add_argument("--ledger", type=Path, required=True)
    p_sum.add_argument("--min-active-seconds", type=int, default=FORMAL_SLOT_MIN_ACTIVE_SECONDS)
    p_sum.add_argument("--control-plane-tool-calls", type=int, default=None)
    p_sum.add_argument("--total-tool-calls", type=int, default=None)
    p_sum.add_argument("--control-plane-context-tokens", type=int, default=None)
    p_sum.add_argument("--total-context-tokens", type=int, default=None)

    p_fold = sub.add_parser(
        "preflight-auto-fold",
        help="Run TS-owned Auto Fold high-watermark & tool-schema resume readiness preflight.",
    )
    p_fold.add_argument("--occupied-tokens", type=int, required=True)
    p_fold.add_argument("--context-window", type=int, required=True)
    p_fold.add_argument("--high-watermark-ratio", type=float, default=0.75)
    p_fold.add_argument("--high-watermark-tokens", type=int, default=None)
    p_fold.add_argument("--uncommitted-anchor", action="store_true")
    p_fold.add_argument("--trust-level", default="tool")
    p_fold.add_argument("--checkpoint-tools-json", default=None)
    p_fold.add_argument("--resume-tools-json", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "summarize":
        ledger = ActiveClockLedger.open(args.ledger)
        payload = ledger.summarize(
            min_active_compute_seconds=args.min_active_seconds,
            max_overhead_ratio=args.max_overhead_ratio,
            control_plane_tool_calls=args.control_plane_tool_calls,
            total_tool_calls=args.total_tool_calls,
            control_plane_context_tokens=args.control_plane_context_tokens,
            total_context_tokens=args.total_context_tokens,
        )
        print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True))
        return 0 if payload["active_budget_met"] else 2

    if args.command == "preflight-auto-fold":
        ckpt_tools = json.loads(args.checkpoint_tools_json) if args.checkpoint_tools_json else None
        resume_tools = json.loads(args.resume_tools_json) if args.resume_tools_json else None
        payload = verify_auto_fold_resume_readiness(
            occupied_tokens=args.occupied_tokens,
            context_window=args.context_window,
            high_watermark_ratio=args.high_watermark_ratio,
            high_watermark_tokens=args.high_watermark_tokens,
            anchor_committed=not args.uncommitted_anchor,
            trust_level=args.trust_level,
            checkpoint_tool_flags=ckpt_tools,
            resume_tool_flags=resume_tools,
        )
        print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True))
        return 0 if payload["ready_for_auto_fold_ablation"] else 2

    raise AssertionError(f"Unhandled command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())

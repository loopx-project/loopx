"""Codex session rollout usage producer for the ``run_usage_v0`` ledger seam.

This is the first shipped measurement source behind
``ingest_usage_into_run_record``: it reads one locally stored Codex CLI
session rollout (JSONL) and returns the session-cumulative token usage as a
provider-neutral observation. Only aggregate ``token_count`` totals, the model
id, the session id, and event timestamps are read; prompts, completions, tool
output, and any other conversational content never enter the measurement.

The rollout must be bound explicitly by the caller. This module performs no
session discovery under ``CODEX_HOME``: guessing the session (for example by
cwd and mtime) risks attributing one concurrent session's spend to another
run, and a wrong attribution is worse than an unknown one. Automatic
discovery, if ever added, needs its own explicitly reviewed contract.

Cumulative-to-delta conversion happens at the run-write boundary. The delta
basis is not a second state file: :func:`session_usage_baseline` reconstructs
each session's last accepted cumulative observation from the run index itself
(telescoping absolute + delta sums per session id), so the durable row append
is the single commit point that also advances the basis. A crash or retry can
never leave the basis behind the ledger — replaying the same rollout books an
idempotent zero delta, a grown rollout books only the non-negative increment,
and interleaved sessions (A, then B, then A again) each rebase against their
own baseline. Callers must hold the per-goal usage booking lock (see
:func:`usage_booking_lock_target`) across basis read + row append so two
concurrent bookings cannot fund two deltas from one stale basis. Missing
optional metrics stay unknown, never zero.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Mapping, MutableMapping, cast

from ..runtime.run_index_duplicates import index_identity
from .usage_collector import (
    UsageRowError,
    ingest_usage_into_run_record,
    normalize_compact_usage_row,
)

CODEX_USAGE_PROVIDER = "codex"
USAGE_BOOKING_LOCK_TARGET = "usage_booking"
_BASELINE_INT_FIELDS = ("input_tokens", "output_tokens", "cache_tokens", "duration_ms")


class CodexSessionUsageError(UsageRowError):
    """Fail-closed diagnostic for unreadable or unusable Codex rollouts."""


class _UnobservedCodexUsage(CodexSessionUsageError):
    """A bound source lacks a token snapshot or the snapshot's model."""


def _parse_timestamp(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def read_codex_session_usage(rollout_path: Path) -> dict[str, Any]:
    """Return one cumulative usage observation from a Codex session rollout.

    Counters are the session-cumulative totals from the newest ``token_count``
    event. ``source_snapshot_id`` binds the observation to the session id plus
    that event's timestamp, so replaying an unchanged rollout keeps the same
    identity (idempotent zero delta) while a grown rollout produces a new
    identity whose delta is taken against the stored previous observation.
    """
    return _read_codex_session_usage(rollout_path)[0]


def read_captured_codex_session_usage(
    rollout_path: Path, capture: bytes, *, expected_session_id: str,
) -> dict[str, Any] | None:
    """Read the same complete bytes that backed an exact native source receipt.

    Bad session provenance raises. A bound capture without usable usage can
    still back source-size estimates.
    """
    try:
        usage, _ = _read_codex_session_usage(
            rollout_path, capture=capture, expected_session_id=expected_session_id,
        )
    except _UnobservedCodexUsage:
        return None
    return usage


def read_codex_rollout_context_telemetry(
    rollout_path: Path,
    *,
    expected_session_id: str,
    capture: bytes | None = None,
) -> dict[str, Any] | None:
    """Stream-read bounded context-window telemetry from one session-bound Codex rollout.

    Scans only aggregate ``token_count`` and native compaction markers in O(line) memory so
    multi-hour rollouts larger than the bounded capture digest cap stay observable without
    loading the full transcript or altering cumulative billing semantics.
    """
    path = Path(rollout_path).expanduser()
    session_id = ""
    total_input: int | None = None
    total_cached: int | None = None
    last_input: int | None = None
    last_cached: int | None = None
    compaction_count = 0

    for item in _rollout_records(path, capture=capture):
        kind = str(item.get("type") or "")
        raw_payload = item.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        if not session_id and kind != "session_meta":
            raise CodexSessionUsageError(f"captured rollout must start with session_meta: {path}")
        if kind == "session_meta":
            metadata_session_id = str(
                payload.get("session_id") or payload.get("id") or ""
            ).strip()
            if not metadata_session_id:
                raise CodexSessionUsageError(f"codex session rollout has no session_meta id: {path}")
            if metadata_session_id != expected_session_id:
                raise CodexSessionUsageError(f"captured rollout belongs to a different session: {path}")
            if session_id and metadata_session_id != session_id:
                raise CodexSessionUsageError(f"codex session rollout has conflicting session_meta ids: {path}")
            session_id = metadata_session_id
        elif kind == "compacted" or (
            kind == "event_msg" and str(payload.get("type") or "") in {"context_compacted", "compacted"}
        ):
            compaction_count += 1
        elif kind == "event_msg" and str(payload.get("type") or "") == "token_count":
            raw_info = payload.get("info")
            info = raw_info if isinstance(raw_info, dict) else {}
            totals = info.get("total_token_usage")
            if isinstance(totals, Mapping):
                inp = totals.get("input_tokens")
                cached = totals.get("cached_input_tokens")
                if type(inp) is int and 0 <= inp <= 2**53 - 1:
                    total_input = inp
                if type(cached) is int and 0 <= cached <= 2**53 - 1:
                    total_cached = cached
            last_usage = info.get("last_token_usage")
            if isinstance(last_usage, Mapping):
                l_inp = last_usage.get("input_tokens")
                l_cached = last_usage.get("cached_input_tokens")
                # Ignore transient 0-token reset markers emitted right after native compaction.
                if type(l_inp) is int and 0 < l_inp <= 2**53 - 1:
                    last_input = l_inp
                    if type(l_cached) is int and 0 <= l_cached <= l_inp:
                        last_cached = l_cached
                    else:
                        last_cached = None

    if not session_id:
        raise CodexSessionUsageError(f"codex session rollout has no session_meta id: {path}")
    if total_input is None and last_input is None and compaction_count == 0:
        return None
    return {
        "provider_input_tokens": total_input,
        "provider_cached_input_tokens": total_cached,
        "last_context_input_tokens": last_input,
        "last_context_cached_input_tokens": last_cached,
        "native_compaction_count": compaction_count,
    }


def _captured_counters_are_consistent(
    totals: Mapping[str, Any], previous: Mapping[str, Any] | None,
) -> bool:
    prior = previous or {}
    for key in ("input_tokens", "output_tokens", "cached_input_tokens"):
        count = totals.get(key)
        before = prior.get(key)
        if key == "cached_input_tokens" and count is None and before is None:
            continue
        if type(count) is not int or not 0 <= count <= 2**53 - 1:
            return False
        if before is not None and count < before:
            return False
    return (totals.get("cached_input_tokens") or 0) <= totals["input_tokens"]


def _rollout_records(path: Path, *, capture: bytes | None = None) -> Iterator[dict[str, Any]]:
    """Scan the opening byte extent, without sampling or retaining transcripts.

    Accounting needs every record, unlike discovery's bounded head sample.
    Memory scales with the largest record, not the entire conversation. The
    opening extent keeps a busy writer from extending this read indefinitely;
    a later observation sees appended usage under its usual snapshot identity.
    """
    try:
        with (path.open("rb") if capture is None else BytesIO(capture)) as stream:
            remaining = os.fstat(stream.fileno()).st_size if capture is None else len(capture)
            line_number = 0
            pending_corrupt_line: int | None = None
            while remaining:
                line = stream.readline(remaining)
                if not line:
                    raise CodexSessionUsageError(
                        f"codex session rollout was truncated during read: {path}"
                    )
                remaining -= len(line)
                line_number += 1
                if capture is not None and not line.endswith(b"\n"):
                    raise CodexSessionUsageError(f"captured rollout has an incomplete record: {path}")
                if not line.strip():
                    continue
                if pending_corrupt_line is not None:
                    raise CodexSessionUsageError(
                        f"codex session rollout line {pending_corrupt_line} is corrupt: {path}"
                    )
                try:
                    text = line.decode("utf-8")
                except UnicodeDecodeError as exc:
                    if capture is None and remaining == 0 and exc.reason == "unexpected end of data":
                        # A writer may be partway through a final UTF-8 codepoint.
                        # Other encoding damage, including a terminated record,
                        # must never be mistaken for an incomplete append.
                        continue
                    raise CodexSessionUsageError(
                        f"codex session rollout line {line_number} is corrupt: {path}"
                    ) from exc
                try:
                    item = json.loads(text)
                except json.JSONDecodeError as exc:
                    if capture is not None:
                        raise CodexSessionUsageError(
                            f"captured rollout line {line_number} is corrupt: {path}"
                        ) from exc
                    # Defer until the next nonblank line: only malformed final
                    # JSON is tolerated. No later event may hide interior damage.
                    pending_corrupt_line = line_number
                    continue
                if isinstance(item, dict):
                    yield item
                elif capture is not None:
                    raise CodexSessionUsageError(
                        f"captured rollout line {line_number} is not an object: {path}"
                    )
    except OSError as exc:
        raise CodexSessionUsageError(
            f"cannot read codex session rollout: {exc}"
        ) from exc


def _read_codex_session_usage(
    rollout_path: Path, *, capture: bytes | None = None, expected_session_id: str | None = None,
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    path = Path(rollout_path).expanduser()
    session_id = ""
    session_started_at: datetime | None = None
    model = ""
    last_totals: Mapping[str, Any] | None = None
    last_totals_at = ""
    last_totals_model = ""
    consistent_capture = True
    trailing_models: list[tuple[str, str]] = []
    for item in _rollout_records(path, capture=capture):
        kind = str(item.get("type") or "")
        raw_payload = item.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        if expected_session_id is not None and not session_id and kind != "session_meta":
            raise CodexSessionUsageError(f"captured rollout must start with session_meta: {path}")
        if kind == "session_meta":
            metadata_session_id = str(
                payload.get("session_id") or payload.get("id") or ""
            ).strip()
            if not metadata_session_id:
                raise CodexSessionUsageError(
                    f"codex session rollout has no session_meta id: {path}"
                )
            if expected_session_id is not None and metadata_session_id != expected_session_id:
                raise CodexSessionUsageError(f"captured rollout belongs to a different session: {path}")
            if session_id and metadata_session_id != session_id:
                raise CodexSessionUsageError(
                    f"codex session rollout has conflicting session_meta ids: {path}"
                )
            if not session_id:
                session_id = metadata_session_id
                session_started_at = _parse_timestamp(
                    payload.get("timestamp") or item.get("timestamp")
                )
        elif kind == "turn_context":
            model_text = str(payload.get("model") or "").strip()
            if model_text:
                model = model_text
                if last_totals is not None:
                    trailing_models.append((str(item.get("timestamp") or ""), model))
        elif kind == "event_msg" and str(payload.get("type") or "") == "token_count":
            raw_info = payload.get("info")
            info = raw_info if isinstance(raw_info, dict) else {}
            totals = info.get("total_token_usage")
            if isinstance(totals, Mapping):
                if not session_id:
                    raise CodexSessionUsageError(
                        f"codex session rollout has usage before session_meta: {path}"
                    )
                if capture is not None and consistent_capture:
                    consistent_capture = _captured_counters_are_consistent(totals, last_totals)
                last_totals = totals
                last_totals_at = str(item.get("timestamp") or "").strip()
                # The model labels this cumulative snapshot only if it was
                # observed before the token_count event. A later turn_context
                # must not relabel an unchanged snapshot on replay.
                last_totals_model = model
                trailing_models.clear()

    if not session_id:
        raise CodexSessionUsageError(
            f"codex session rollout has no session_meta id: {path}"
        )
    unobserved_error = (
        _UnobservedCodexUsage if capture is not None else CodexSessionUsageError
    )
    if not consistent_capture:
        raise _UnobservedCodexUsage(f"captured rollout has inconsistent token counters: {path}")
    if last_totals is None:
        raise unobserved_error(
            f"codex session rollout has no token_count usage events: {path}"
        )
    if not last_totals_model:
        raise unobserved_error(
            f"codex session rollout has no turn_context model id: {path}"
        )

    duration_ms: int | None = None
    observed_at = _parse_timestamp(last_totals_at)
    if session_started_at is not None and observed_at is not None:
        elapsed_seconds = (observed_at - session_started_at).total_seconds()
        if elapsed_seconds >= 0:
            duration_ms = int(elapsed_seconds * 1000)

    observation: dict[str, Any] = {
        "input_tokens": last_totals.get("input_tokens"),
        "output_tokens": last_totals.get("output_tokens"),
        "cache_tokens": last_totals.get("cached_input_tokens"),
        "provider": CODEX_USAGE_PROVIDER,
        "model": last_totals_model,
        "session_id": session_id,
        "source_snapshot_id": f"codex:{session_id}:{last_totals_at or 'unanchored'}",
        "measurement_kind": "absolute",
    }
    if duration_ms is not None:
        observation["duration_ms"] = duration_ms
    return observation, trailing_models


def usage_booking_lock_target(runs_dir: Path) -> Path:
    """Return the per-goal lock target serializing usage basis read + append."""
    return Path(runs_dir) / USAGE_BOOKING_LOCK_TARGET


def book_codex_session_usage(
    record: MutableMapping[str, Any],
    rollout_path: Path,
    index_path: Path,
    *,
    index_record: MutableMapping[str, Any] | None = None,
) -> None:
    """Read the rollout and ingest its typed usage row onto the run record.

    The delta basis is the session's ledger baseline from ``index_path``.
    Callers must hold the usage booking lock across this call and the run row
    append it funds, so concurrent bookings serialize on one basis.
    """
    observation, trailing_models = _read_codex_session_usage(rollout_path)
    baseline = session_usage_baseline(index_path, str(observation["session_id"]))
    binding = {
        "schema_version": "codex_usage_binding_v1",
        "source_snapshot_id": observation["source_snapshot_id"],
        "model": observation["model"],
    }
    if (
        baseline is not None
        and baseline["source_snapshot_id"] == observation["source_snapshot_id"]
        and not baseline["binding_recorded"]
        and baseline["model"] != observation["model"]
        and baseline["model"] == _legacy_model_at_booking(
            trailing_models, baseline["snapshot_first_booked_at"],
            observation["source_snapshot_id"].removeprefix(
                f"codex:{observation['session_id']}:"
            ),
        )
    ):
        # Reconcile only a label reproduced by the old reader at first booking.
        # The shared collector still validates every counter and optional field.
        binding["legacy_model"] = baseline["model"]
        baseline = {**baseline, "model": observation["model"]}
    ingest_usage_into_run_record(
        record,
        {key: value for key, value in observation.items() if key != "session_id"},
        previous_snapshot=baseline,
        index_record=index_record,
    )
    record["codex_usage_binding"] = binding
    if index_record is not None:
        index_record["codex_usage_binding"] = dict(binding)


def _legacy_model_at_booking(
    trailing_models: list[tuple[str, str]], booked_at: Any, snapshot_at: str,
) -> str | None:
    """Reproduce the old final-context label using only pre-booking evidence."""
    booked = _parse_timestamp(booked_at)
    snapshot = _parse_timestamp(snapshot_at)
    if booked is None or snapshot is None or booked.tzinfo is None or snapshot.tzinfo is None:
        return None
    if booked < snapshot:
        return None
    model = None
    previous = snapshot
    for timestamp, label in trailing_models:
        observed = _parse_timestamp(timestamp)
        if observed is None or observed.tzinfo is None or observed <= previous:
            return None
        previous = observed
        if observed <= booked:
            model = label
    return model


def _usage_index_records(index_path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    try:
        stream = index_path.open(encoding="utf-8")
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CodexSessionUsageError(
            f"cannot read run index for the usage basis: {exc}"
        ) from exc
    try:
        with stream:
            for line_number, line in enumerate(stream, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise CodexSessionUsageError(
                        f"run index row {line_number} is corrupt: {index_path}"
                    ) from exc
                if isinstance(row, dict):
                    yield line_number, row
    except OSError as exc:
        raise CodexSessionUsageError(
            f"cannot read run index for the usage basis: {exc}"
        ) from exc


def session_usage_baseline(
    index_path: Path, session_id: str
) -> dict[str, Any] | None:
    """Reconstruct the session's last accepted cumulative observation.

    The run index append is the ledger's single commit point: a usage booking
    exists exactly when its row is durable. Summing the session's absolute and
    delta rows telescopes back to the last accepted cumulative observation, so
    there is no second basis state that a crash between writes could leave
    stale. ``None`` means the session has never been booked (absolute intake).
    Corrupt index rows fail closed: skipping a booked row would shrink the
    basis and double-book real spend. Callers must hold the usage booking lock
    while reading the basis and appending the row it funds.
    Buffer one record at a time; retain only the selected session's aggregate
    metadata and row identities needed for duplicate suppression.
    """
    sid = str(session_id or "").strip()
    if not sid:
        raise CodexSessionUsageError("usage observation has no session id")
    prefix = f"{CODEX_USAGE_PROVIDER}:{sid}:"
    int_totals: dict[str, int | None] = {field: None for field in _BASELINE_INT_FIELDS}
    cost_total: float | None = None
    last_usage: Mapping[str, Any] | None = None
    snapshot_first_booked_at: Any = None
    binding_recorded = False
    seen_rows: set[tuple[str, str, str]] = set()
    for line_number, row in _usage_index_records(index_path):
        raw_usage = row.get("usage")
        if not isinstance(raw_usage, dict):
            continue
        if not str(raw_usage.get("source_snapshot_id") or "").startswith(prefix):
            continue
        try:
            usage = normalize_compact_usage_row(raw_usage)
        except UsageRowError as exc:
            raise CodexSessionUsageError(
                f"run index row {line_number} has invalid usage: {index_path}: {exc}"
            ) from exc
        if usage["provider"] != CODEX_USAGE_PROVIDER:
            raise CodexSessionUsageError(
                f"run index row {line_number} usage.provider must be codex: {index_path}"
            )
        if not str(usage["source_snapshot_id"]).startswith(prefix):
            raise CodexSessionUsageError(
                f"run index row {line_number} usage source does not match session: {index_path}"
            )
        identity = index_identity(row)
        if identity in seen_rows:
            continue
        seen_rows.add(identity)
        for field in _BASELINE_INT_FIELDS:
            value = usage.get(field)
            if value is None:
                continue
            int_totals[field] = (int_totals[field] or 0) + cast(int, value)
        cost = usage.get("cost_usd")
        if cost is not None:
            cost_total = (cost_total or 0.0) + cast(float, cost)
        if last_usage is None or last_usage["source_snapshot_id"] != usage["source_snapshot_id"]:
            snapshot_first_booked_at = row.get("generated_at")
            binding_recorded = False
                #  any marker keeps this snapshot on the strict path.
        binding_recorded = binding_recorded or "codex_usage_binding" in row
        last_usage = usage
    if last_usage is None:
        return None
    return {
        "session_id": sid,
        "snapshot_first_booked_at": snapshot_first_booked_at,
        "binding_recorded": binding_recorded,
        "source_snapshot_id": str(last_usage.get("source_snapshot_id") or ""),
        "input_tokens": int_totals["input_tokens"],
        "output_tokens": int_totals["output_tokens"],
        "cache_tokens": int_totals["cache_tokens"],
        "cost_usd": cost_total,
        "duration_ms": int_totals["duration_ms"],
        "provider": last_usage.get("provider"),
        "model": last_usage.get("model"),
    }

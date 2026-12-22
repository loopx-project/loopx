"""Owner-local CLI readback for the reliability-diagnostics ledger."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..capabilities.reliability_diagnostics import EnvelopeRejection

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "CAPABILITY_ID": ("..capabilities.reliability_diagnostics", "CAPABILITY_ID"),
    "OBSERVER_ENVELOPE_SCHEMA_VERSION": (
        "..capabilities.reliability_diagnostics",
        "OBSERVER_ENVELOPE_SCHEMA_VERSION",
    ),
    "OBSERVER_STATS_SCHEMA_VERSION": (
        "..capabilities.reliability_diagnostics",
        "OBSERVER_STATS_SCHEMA_VERSION",
    ),
    "EnvelopeRejection": ("..capabilities.reliability_diagnostics", "EnvelopeRejection"),
    "ObserverEnvelopeError": ("..capabilities.reliability_diagnostics", "ObserverEnvelopeError"),
    "append_ledger_records": ("..capabilities.reliability_diagnostics", "append_ledger_records"),
    "build_diagnostic_projection": ("..capabilities.reliability_diagnostics", "build_diagnostic_projection"),
    "build_integrity_receipt": ("..capabilities.reliability_diagnostics", "build_integrity_receipt"),
    "ledger_ref": ("..capabilities.reliability_diagnostics", "ledger_ref"),
    "normalize_observer_envelope": ("..capabilities.reliability_diagnostics", "normalize_observer_envelope"),
    "normalize_observer_stats": ("..capabilities.reliability_diagnostics", "normalize_observer_stats"),
    "parse_ndjson_lines": ("..capabilities.reliability_diagnostics", "parse_ndjson_lines"),
    "read_ledger": ("..capabilities.reliability_diagnostics", "read_ledger"),
    "read_ledger_records": ("..capabilities.reliability_diagnostics", "read_ledger_records"),
    "resolve_ledger_path": ("..capabilities.reliability_diagnostics.ledger", "resolve_ledger_path"),
    "load_registry": ("..history", "load_registry"),
    "resolve_runtime_root": ("..paths", "resolve_runtime_root"),
}


def _resolve(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))

PrintPayload = Callable[
    [dict[str, Any], str, Callable[[dict[str, Any]], str]], str | None
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]

INGEST_VIOLATION_SCHEMA_VERSION = "reliability_ingest_violation_v0"


@dataclass(frozen=True)
class _AcceptedIngestRecord:
    value: dict[str, Any]
    kind: str


class _IngestRecordRejected(ValueError):
    def __init__(self, reason: EnvelopeRejection) -> None:
        super().__init__(reason.value)
        self.reason = reason


def register_reliability_diagnostics_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: AddFormat,
) -> None:
    parser = subparsers.add_parser(
        "reliability-diagnostics",
        help="Read back the L1 shadow-observer ledger: ingest, receipt, status.",
    )
    commands = parser.add_subparsers(
        dest="reliability_diagnostics_command", required=True
    )
    ingest = commands.add_parser(
        "ingest",
        help="Validate observer envelopes and append accepted ones to the goal ledger.",
    )
    add_subcommand_format(ingest)
    ingest.add_argument("--goal-id", required=True)
    ingest.add_argument(
        "--input", required=True, help="NDJSON file path, or - for stdin."
    )
    receipt = commands.add_parser(
        "receipt", help="Render the treatment-integrity receipt."
    )
    add_subcommand_format(receipt)
    receipt.add_argument("--goal-id", required=True)
    status = commands.add_parser(
        "status", help="Render the read-only diagnostic projection."
    )
    add_subcommand_format(status)
    status.add_argument("--goal-id", required=True)
    status.add_argument(
        "--as-of", help="Timezone-aware ISO-8601 time used for stall age."
    )
    status.add_argument(
        "--with-receipt",
        action="store_true",
        help="Include integrity evidence from the same ledger read; grants no control authority.",
    )
    status.add_argument(
        "--expected-binding",
        help="JSON object pinning provider_id, observer_id, session_id and typed run_identity; requires --as-of and --max-observation-age-ms.",
    )
    status.add_argument("--max-observation-age-ms", type=int)


def _render(payload: dict[str, Any]) -> str:
    lines = [f"# Reliability Diagnostics ({payload.get('command')})", ""]
    for key in ("goal_id", "ledger_ref", "appended_record_count", "rejected_by_reason"):
        if key in payload:
            lines.append(f"- {key}: `{payload[key]}`")
    for section in ("receipt", "projection"):
        body = payload.get(section)
        if isinstance(body, dict):
            lines.append(
                f"- {section}.status: `{body.get('status') or body.get('integrity', {}).get('status')}`"
            )
            for key in (
                "stage",
                "binding",
                "signals",
                "reason_codes",
                "lost_event_count",
                "backpressure_drop_count",
            ):
                if key in body:
                    lines.append(f"- {section}.{key}: `{body[key]}`")
    return "\n".join(lines) + "\n"


def _normalize_stats_for_ingest(
    record: dict[str, Any],
    goal_id: str,
) -> _AcceptedIngestRecord:
    rejection = _resolve("EnvelopeRejection")
    try:
        normalized = _resolve("normalize_observer_stats")(record)
    except ValueError as exc:
        raise _IngestRecordRejected(rejection.SCHEMA_MISMATCH) from exc
    if normalized.goal_id != goal_id:
        raise _IngestRecordRejected(rejection.IDENTITY_INVALID)
    return _AcceptedIngestRecord(normalized.as_dict(), "stats")


def _normalize_envelope_for_ingest(
    record: dict[str, Any],
    goal_id: str,
) -> _AcceptedIngestRecord:
    try:
        normalized = _resolve("normalize_observer_envelope")(record)
    except _resolve("ObserverEnvelopeError") as exc:
        raise _IngestRecordRejected(exc.reason) from exc
    if normalized.goal_id != goal_id:
        raise _IngestRecordRejected(_resolve("EnvelopeRejection").IDENTITY_INVALID)
    return _AcceptedIngestRecord(normalized.as_dict(), "envelope")


def _normalize_ingest_record(record: Any, goal_id: str) -> _AcceptedIngestRecord:
    rejection = _resolve("EnvelopeRejection")
    if not isinstance(record, dict):
        raise _IngestRecordRejected(rejection.SCHEMA_MISMATCH)
    schema = record.get("schema_version")
    if schema == _resolve("OBSERVER_STATS_SCHEMA_VERSION"):
        return _normalize_stats_for_ingest(record, goal_id)
    if schema == _resolve("OBSERVER_ENVELOPE_SCHEMA_VERSION"):
        return _normalize_envelope_for_ingest(record, goal_id)
    raise _IngestRecordRejected(rejection.SCHEMA_MISMATCH)


def _expand_path(value: str | Path, flag: str) -> Path:
    try:
        return Path(value).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} could not expand home directory: {exc}") from exc


def _ingest(path: Path, goal_id: str, source: str) -> dict[str, Any]:
    if not source.strip():
        raise ValueError("--input must be a non-empty path or '-'")
    if source == "-":
        lines = sys.stdin.read().splitlines()
    else:
        lines = _expand_path(source, "--input").read_text(encoding="utf-8").splitlines()
    parsed, malformed = _resolve("parse_ndjson_lines")(lines)
    accepted_records: list[dict[str, Any]] = []
    accepted_by_kind = {"envelope": 0, "stats": 0}
    rejected_by_reason: dict[str, int] = {}

    def reject(reason: EnvelopeRejection) -> None:
        rejected_by_reason[reason.value] = rejected_by_reason.get(reason.value, 0) + 1

    for record in parsed:
        try:
            accepted = _normalize_ingest_record(record, goal_id)
        except _IngestRecordRejected as exc:
            reject(exc.reason)
            continue
        accepted_records.append(accepted.value)
        accepted_by_kind[accepted.kind] += 1

    if malformed:
        schema_mismatch = _resolve("EnvelopeRejection").SCHEMA_MISMATCH.value
        rejected_by_reason[schema_mismatch] = (
            rejected_by_reason.get(schema_mismatch, 0)
            + malformed
        )
    append_records = _resolve("append_ledger_records")
    appended = append_records(path, accepted_records)
    rejected_event_count = sum(rejected_by_reason.values())
    gate_recorded = rejected_event_count > 0
    if gate_recorded:
        # The gate record is intentionally not an observer schema. The ledger
        # reader retains it as a durable invalid-record reason instead of
        # silently forgetting input that the ingest boundary refused.
        appended += append_records(
            path,
            [
                {
                    "schema_version": INGEST_VIOLATION_SCHEMA_VERSION,
                    "capability_id": _resolve("CAPABILITY_ID"),
                    "goal_id": goal_id,
                    "emitted_at": _now(),
                    "malformed_line_count": malformed,
                    "rejected_event_count": rejected_event_count,
                    "rejected_by_reason": dict(sorted(rejected_by_reason.items())),
                }
            ],
        )
    return {
        "ok": True,
        "command": "ingest",
        "goal_id": goal_id,
        "ledger_ref": _resolve("ledger_ref")(goal_id),
        "appended_record_count": appended,
        "accepted_envelope_count": accepted_by_kind["envelope"],
        "passthrough_stats_count": accepted_by_kind["stats"],
        "rejected_event_count": rejected_event_count,
        "rejected_by_reason": dict(sorted(rejected_by_reason.items())),
        "malformed_line_count": malformed,
        "observer_failure_count": 0,
        "ingest_gate_recorded": gate_recorded,
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _resolve_diagnostics_runtime_root(
    registry_path: Path,
    runtime_root_arg: str | None,
) -> Path:
    if runtime_root_arg is not None:
        if not str(runtime_root_arg).strip():
            raise ValueError("--runtime-root must be a non-empty path")
        try:
            return _resolve("resolve_runtime_root")(
                {}, runtime_root_arg, registry_path=registry_path
            )
        except RuntimeError as exc:
            raise ValueError(
                f"--runtime-root could not expand home directory: {exc}"
            ) from exc
    try:
        return _resolve("resolve_runtime_root")(
            _resolve("load_registry")(registry_path),
            None,
            registry_path=registry_path,
        )
    except RuntimeError as exc:
        raise ValueError(
            f"common_runtime_root could not expand home directory: {exc}"
        ) from exc


def handle_reliability_diagnostics_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    if args.command != "reliability-diagnostics":
        return None
    goal_id = str(args.goal_id)
    try:
        runtime_root = _resolve_diagnostics_runtime_root(registry_path, runtime_root_arg)
        command = args.reliability_diagnostics_command
        path = _resolve("resolve_ledger_path")(runtime_root, goal_id, for_write=command == "ingest")
        if command == "ingest":
            payload = _ingest(path, goal_id, str(args.input))
        else:
            records, malformed = _resolve("read_ledger_records")(path)
            reading = _resolve("read_ledger")(
                records, goal_id=goal_id, malformed_line_count=malformed
            )
            payload = {
                "ok": True,
                "command": command,
                "goal_id": goal_id,
                "ledger_ref": path.relative_to(runtime_root.expanduser()).as_posix(),
            }
            if command == "receipt":
                payload["receipt"] = _resolve("build_integrity_receipt")(reading)
            else:
                expected_binding = None
                if args.expected_binding is not None:
                    expected_binding = json.loads(args.expected_binding)
                    if not isinstance(expected_binding, dict):
                        raise ValueError("expected_binding must be a JSON object")
                payload["projection"] = _resolve("build_diagnostic_projection")(
                    reading,
                    as_of=args.as_of,
                    expected_binding=expected_binding,
                    max_observation_age_ms=args.max_observation_age_ms,
                )
                if args.with_receipt:
                    payload["receipt"] = _resolve("build_integrity_receipt")(reading)
    except (OSError, ValueError) as exc:
        print(f"error: {_resolve('CAPABILITY_ID')}: {exc}", file=sys.stderr)
        return 2
    print_payload(payload, output_format(args), _render)
    return 0

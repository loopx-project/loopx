"""Reliability Diagnostics: the L1 shadow-observer contract."""

from importlib import import_module
from typing import Any

_EXPORTS: dict[str, str] = {
    "CAPABILITY_ID": ".envelope",
    "CONTROL_FIELD_FAMILIES": ".envelope",
    "DSH_PROVIDER_ID": ".envelope",
    "ENVELOPE_FIELDS": ".envelope",
    "OBSERVER_ENVELOPE_SCHEMA_VERSION": ".envelope",
    "OBSERVER_STATS_SCHEMA_VERSION": ".envelope",
    "RAW_MATERIAL_FIELD_FAMILIES": ".envelope",
    "SOURCE_REF_FIELDS": ".envelope",
    "SUMMARY_FIELDS": ".envelope",
    "ClockSource": ".envelope",
    "EnvelopeRejection": ".envelope",
    "ObserverEnvelope": ".envelope",
    "ObserverEnvelopeError": ".envelope",
    "ObserverEventKind": ".envelope",
    "normalize_observer_envelope": ".envelope",
    "FIXTURE_GOAL_ID": ".fixture",
    "dsh_fixture_records": ".fixture",
    "run_dsh_fixture": ".fixture",
    "DEFAULT_BUFFER_BOUND": ".intake",
    "RUN_IDENTITY_FIELDS": ".intake",
    "ObserverRunIdentity": ".intake",
    "ObserverStats": ".intake",
    "ShadowObserverIntake": ".intake",
    "normalize_observer_run_identity": ".intake",
    "normalize_observer_stats": ".intake",
    "LEDGER_DIRNAME": ".ledger",
    "append_ledger_records": ".ledger",
    "ledger_path": ".ledger",
    "ledger_ref": ".ledger",
    "parse_ndjson_lines": ".ledger",
    "read_ledger_records": ".ledger",
    "DIAGNOSTIC_PROJECTION_SCHEMA_VERSION": ".projection",
    "DiagnosticSignal": ".projection",
    "DiagnosticStage": ".projection",
    "build_diagnostic_projection": ".projection",
    "INTEGRITY_RECEIPT_SCHEMA_VERSION": ".receipt",
    "LedgerReading": ".receipt",
    "ReceiptReason": ".receipt",
    "ReceiptStatus": ".receipt",
    "build_integrity_receipt": ".receipt",
    "read_ledger": ".receipt",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))

__all__ = [
    "CAPABILITY_ID",
    "CONTROL_FIELD_FAMILIES",
    "DEFAULT_BUFFER_BOUND",
    "DIAGNOSTIC_PROJECTION_SCHEMA_VERSION",
    "DSH_PROVIDER_ID",
    "ENVELOPE_FIELDS",
    "FIXTURE_GOAL_ID",
    "INTEGRITY_RECEIPT_SCHEMA_VERSION",
    "LEDGER_DIRNAME",
    "OBSERVER_ENVELOPE_SCHEMA_VERSION",
    "OBSERVER_STATS_SCHEMA_VERSION",
    "RAW_MATERIAL_FIELD_FAMILIES",
    "RUN_IDENTITY_FIELDS",
    "SOURCE_REF_FIELDS",
    "SUMMARY_FIELDS",
    "ClockSource",
    "DiagnosticSignal",
    "DiagnosticStage",
    "EnvelopeRejection",
    "LedgerReading",
    "ObserverEnvelope",
    "ObserverEnvelopeError",
    "ObserverEventKind",
    "ObserverRunIdentity",
    "ObserverStats",
    "ReceiptReason",
    "ReceiptStatus",
    "ShadowObserverIntake",
    "append_ledger_records",
    "build_diagnostic_projection",
    "build_integrity_receipt",
    "dsh_fixture_records",
    "ledger_path",
    "ledger_ref",
    "normalize_observer_envelope",
    "normalize_observer_run_identity",
    "normalize_observer_stats",
    "parse_ndjson_lines",
    "read_ledger",
    "read_ledger_records",
    "run_dsh_fixture",
]

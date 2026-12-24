from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

__all__ = [
    "LOCAL_PATH_PATTERNS",
    "PUBLIC_BOUNDARY_PATTERNS",
    "PUBLIC_SAFE_BOUNDARY_FIELDS",
    "public_safe_boundary",
    "redact_public_text",
    "scan_public_boundary_text",
]

_LAZY_PATTERN_EXPORTS = {
    "LOCAL_PATH_PATTERNS": "PRESENTATION_LOCAL_PATH_PATTERNS",
    "PUBLIC_BOUNDARY_PATTERNS": "PRESENTATION_PUBLIC_BOUNDARY_PATTERNS",
}


def _resolve_pattern_export(name: str) -> Any:
    if name in globals():
        return globals()[name]
    return __getattr__(name)


def __getattr__(name: str) -> Any:
    target = _LAZY_PATTERN_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from .. import public_safe_text

    value = getattr(public_safe_text, target)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_PATTERN_EXPORTS))

PUBLIC_SAFE_BOUNDARY_FIELDS = (
    "raw_logs_recorded",
    "raw_transcripts_recorded",
    "raw_connector_payloads_recorded",
    "credential_values_recorded",
    "absolute_paths_recorded",
    "private_source_bodies_recorded",
)

def public_safe_boundary() -> dict[str, bool]:
    return {field: False for field in PUBLIC_SAFE_BOUNDARY_FIELDS}


def redact_public_text(
    value: Any,
    *,
    limit: int,
    replacements: Mapping[str, str] | None = None,
    truncation_marker: str = "...",
) -> str:
    text = str(value or "").strip()
    for source, target in (replacements or {}).items():
        text = text.replace(source, target)
    local_path_patterns = _resolve_pattern_export("LOCAL_PATH_PATTERNS")
    for pattern in local_path_patterns:
        text = pattern.sub("<local-path-redacted>", text)
    text = re.sub(r"\s+", " ", text)
    if len(text) > limit:
        return text[: max(0, limit - 1)].rstrip() + truncation_marker
    return text


def scan_public_boundary_text(text: str) -> dict[str, object]:
    """Scan text for obvious private material before public presentation.

    Returns ``{"ok": bool, "warnings": [label, ...]}``. The scanner is the
    canonical public/private boundary check for generated presentation text;
    the static-site exporter and the session dash generator share it.
    """

    public_boundary_patterns = _resolve_pattern_export("PUBLIC_BOUNDARY_PATTERNS")
    warnings = [
        label
        for label, pattern in public_boundary_patterns
        if pattern.search(text)
    ]
    return {"ok": not warnings, "warnings": warnings}

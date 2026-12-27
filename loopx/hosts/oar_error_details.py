"""Structured reason decoding for errors returned by the OAR session host."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

RESUME_CWD_REASONS = frozenset({
    "not_listed", "other_cwd", "cwd_unreported", "listing_unavailable",
})
RESUME_CWD_ERROR_CODES = frozenset({
    "oar_resume_cwd_mismatch", "oar_resume_cwd_unlisted", "oar_resume_cwd_unverified",
})


def resume_cwd_reason_from_error(error: Mapping[str, Any]) -> str | None:
    """Read ResumeCwdError.reason from top-level or serialized error details."""
    candidates: list[object] = [error.get("resume_cwd_reason"), error.get("reason")]
    details = error.get("details")
    if isinstance(details, Mapping):
        candidates.extend([details.get("resume_cwd_reason"), details.get("reason")])
    # Support the previous structured alias, without classifying free text.
    values = [candidate for candidate in candidates if candidate is not None]
    if not values:
        return None
    reason = values[0]
    if isinstance(reason, str) and reason in RESUME_CWD_REASONS and all(v == reason for v in values):
        return reason
    return "listing_unavailable"


def _structured_path(error: Mapping[str, Any], snake: str, camel: str) -> str | None:
    candidates: list[object] = [error.get(snake), error.get(camel)]
    details = error.get("details")
    if isinstance(details, Mapping):
        candidates.extend([details.get(snake), details.get(camel)])
    values = [candidate for candidate in candidates if candidate is not None]
    if not values:
        return None
    first = values[0]
    if isinstance(first, str) and first.strip() and all(v == first for v in values):
        return first
    return None


def resume_cwd_paths_from_error(error: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Read ``(saved_cwd, requested_cwd)`` from top-level or serialized error details."""
    return (
        _structured_path(error, "saved_cwd", "savedCwd"),
        _structured_path(error, "requested_cwd", "requestedCwd"),
    )


def resume_cwd_error_code(code: str, reason: str | None) -> str:
    """Normalize a typed OAR resume-cwd failure to its canonical error code."""
    if reason == "not_listed":
        return "oar_resume_cwd_unlisted"
    if reason in {"listing_unavailable", "cwd_unreported"}:
        return "oar_resume_cwd_unverified"
    if reason == "other_cwd":
        return "oar_resume_cwd_mismatch"
    return code if code in RESUME_CWD_ERROR_CODES else "oar_resume_cwd_unverified"

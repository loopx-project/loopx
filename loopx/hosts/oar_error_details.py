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
    elif isinstance(details, list):
        # Compatibility with hosts that expose validation-style string details.
        for detail in details:
            if not isinstance(detail, str):
                continue
            text = detail.strip()
            for prefix in ("resume_cwd_reason=", "resume_cwd_reason:", "reason=", "reason:"):
                if text.startswith(prefix):
                    candidates.append(text[len(prefix):].strip())
                    break
    for candidate in candidates:
        if isinstance(candidate, str) and candidate in RESUME_CWD_REASONS:
            return candidate
    return None

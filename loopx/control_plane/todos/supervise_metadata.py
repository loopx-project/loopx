"""Transport codec for the supervision field shared by Todo metadata and compact reads."""

from __future__ import annotations

import json
import re

TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION = "todo_supervise_recommendation_v0"
_SUPERVISE_REC_FIELDS = frozenset({"schema_version", "action", "summary", "reversible", "note"})


def normalize_todo_supervise_recommendation(value: object) -> dict[str, object] | None:
    """Thin Python transport validator for `supervise_recommendation_v0` (canonical rules in TS)."""

    if value is None:
        return None
    candidate: object = value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            candidate = json.loads(stripped)
        except json.JSONDecodeError:
            return None
    if not isinstance(candidate, dict):
        return None
    if set(candidate) - _SUPERVISE_REC_FIELDS:
        return None
    if "schema_version" in candidate and candidate.get("schema_version") != TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION:
        return None
    action = str(candidate.get("action") or "").strip().lower()
    if action not in ("complete", "delegate"):
        return None
    reversible = candidate.get("reversible")
    if not isinstance(reversible, bool):
        return None
    raw_summary = candidate.get("summary")
    if not isinstance(raw_summary, str):
        return None
    summary = " ".join(raw_summary.split())
    if not summary or len(summary) > 240:
        return None
    private_pat = re.compile(r"(?:^|[\s\"'`])(?:/(?:Users|home|data\d+|root|private/var)/|[A-Za-z]:\\|\\\\[A-Za-z0-9._-]+\\)")
    if private_pat.search(summary):
        return None
    out: dict[str, object] = {
        "schema_version": TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION,
        "action": action,
        "summary": summary,
        "reversible": reversible,
    }
    raw_note = candidate.get("note")
    if raw_note is not None:
        if not isinstance(raw_note, str):
            return None
        note = " ".join(raw_note.split())
        if len(note) > 400 or (note and private_pat.search(note)):
            return None
        if note:
            out["note"] = note
    return out


def _normalize_optional_supervise_recommendation_for_write(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    normalized = normalize_todo_supervise_recommendation(value)
    if normalized is None:
        raise ValueError("supervise_recommendation must be a valid todo_supervise_recommendation_v0 object")
    return normalized


def supervise_recommendation_metadata_value(value: object) -> str | None:

    normalized = _normalize_optional_supervise_recommendation_for_write(value)
    return None if normalized is None else json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))

"""Transport codec for the supervision field shared by Todo metadata and compact reads."""

from __future__ import annotations

import json
import re

TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION = "todo_supervise_recommendation_v0"
_SUPERVISE_REC_FIELDS = frozenset({"schema_version", "action", "summary", "reversible", "note"})


_PRIVATE_SUPERVISE_PATH = re.compile(r"(?:^|[\s\"'`])(?:/(?:Users|home|data\d+|root|private/var)/|[A-Za-z]:\\|\\\\[A-Za-z0-9._-]+\\)")


def normalize_todo_supervise_recommendation(value: object) -> dict[str, object] | None:
    """Validate transport fields only. TypeScript decides supervision eligibility."""
    if isinstance(value, str):
        try:
            value = json.loads(value.strip())
        except json.JSONDecodeError:
            return None
    if not isinstance(value, dict) or value.keys() - _SUPERVISE_REC_FIELDS:
        return None
    version = TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION
    if value.get("schema_version", version) != version:
        return None
    action = str(value.get("action") or "").strip().lower()
    reversible = value.get("reversible")
    if action not in ("complete", "delegate") or not isinstance(reversible, bool):
        return None
    out: dict[str, object] = {"schema_version": version, "action": action}
    for key, limit in (("summary", 240), ("note", 400)):
        raw = value.get(key)
        if raw is None and key == "note":
            continue
        if not isinstance(raw, str):
            return None
        text = " ".join(raw.split())
        if len(text) > limit or _PRIVATE_SUPERVISE_PATH.search(text):
            return None
        if text:
            out[key] = text
        if key == "summary":
            if not text:
                return None
            out["reversible"] = reversible
    return out


def _normalize_optional_supervise_recommendation_for_write(value: object) -> dict[str, object] | None:
    normalized = normalize_todo_supervise_recommendation(value)
    if value is not None and normalized is None:
        raise ValueError("supervise_recommendation must be a valid todo_supervise_recommendation_v0 object")
    return normalized


def supervise_recommendation_metadata_value(value: object) -> str | None:
    normalized = _normalize_optional_supervise_recommendation_for_write(value)
    return None if normalized is None else json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
import re
from typing import Any


PROGRESS_OBSERVATION_SCHEMA_VERSION = "typed_progress_observation_v0"
_STABLE_PROGRESS_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


@lru_cache(maxsize=4096)
def _normalize_progress_identifier_str(raw: str) -> str | None:
    normalized = raw.strip()
    return normalized if _STABLE_PROGRESS_ID.fullmatch(normalized) else None


def normalize_progress_identifier(value: Any) -> str | None:
    """Return one opaque public-safe progress identifier or ``None``."""

    if value is None or value == "":
        return None
    if type(value) is str:
        return _normalize_progress_identifier_str(value)
    return _normalize_progress_identifier_str(str(value or ""))


class ProgressResultClass(StrEnum):
    """Typed result classes shared by progress writers and settlement readers."""

    ADVANCED = "advanced"
    UNCHANGED = "unchanged"
    BLOCKED = "blocked"
    EXPLORATION_EXHAUSTED = "exploration_exhausted"
    NO_FOLLOWUP = "no_followup"

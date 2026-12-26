"""Read retained task-lease JSON and report transport errors.

Current lifecycle decisions, generation validation and writes belong to the
TypeScript owner. Historical readers do not mint or rewrite lease records.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .work_item_regular_file_io import read_regular_file_text

TASK_LEASE_SCHEMA_VERSION = "task_lease_v0"
_MAX_TASK_LEASE_BYTES = 1 * 1024 * 1024


class TaskLeaseError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.payload = payload or {}


def read_lease(path: Path) -> dict[str, Any] | None:
    raw = read_regular_file_text(
        path,
        max_bytes=_MAX_TASK_LEASE_BYTES,
        label="task lease file",
        allow_hard_links=False,
        missing_ok=True,
    )
    if raw is None:
        return None
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise TaskLeaseError(
            f"lease file is not valid JSON: {path}",
            code="corrupt_lease",
            payload={"lease_path": str(path), "error": str(exc)},
        ) from exc
    if not isinstance(payload, dict):
        raise TaskLeaseError(
            f"lease file must contain an object: {path}",
            code="corrupt_lease",
            payload={"lease_path": str(path)},
        )
    return payload

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from collections.abc import Callable

from .file_lock import exclusive_file_lock, write_bytes_atomic
from .public_safe_text import (
    LETTER_LED_COMPACT_TOKEN_PATTERN as _DOMAIN_STATE_TOKEN_RE,
)


def _domain_state_token(value: str, *, field: str) -> str:
    token = str(value or "").strip()
    if not token:
        raise ValueError(f"{field} must be non-empty")
    if not _DOMAIN_STATE_TOKEN_RE.match(token):
        raise ValueError(
            f"{field} must be a compact token using letters, digits, dot, colon, dash, or underscore"
        )
    return token


def default_domain_state_file_path(
    *,
    project: str | Path = ".",
    goal_id: str,
    domain_pack: str,
    filename: str,
) -> Path:
    """Return the project-local domain-state path for a goal and pack."""

    compact_goal_id = _domain_state_token(goal_id, field="goal_id")
    compact_pack = _domain_state_token(domain_pack, field="domain_pack")
    compact_filename = _domain_state_token(filename, field="filename")
    return (
        Path(project).expanduser()
        / ".loopx"
        / "domain-state"
        / compact_goal_id
        / compact_pack
        / compact_filename
    )


@contextmanager
def locked_domain_state_jsonl(
    path: Path, *, agent_id: str | None = None, operation: str | None = None,
) -> Iterator[Callable[[list[dict[str, Any]]], None]]:
    """Hold a ledger for read, replacement and readback in the calling process and thread.

    Callers combining ledgers acquire locks in their established order and
    recheck the input snapshot before replacing the complete set of rows.
    """
    path = path.expanduser().absolute()
    with exclusive_file_lock(path, agent_id=agent_id, operation=operation):
        owner = (os.getpid(), threading.get_ident())
        active = True

        def replace(rows: list[dict[str, Any]]) -> None:
            if not active or (os.getpid(), threading.get_ident()) != owner:
                raise RuntimeError("domain-state replacement requires its active lock")
            payload = "".join(
                json.dumps(row, sort_keys=True, ensure_ascii=False) + os.linesep
                for row in rows
            )
            write_bytes_atomic(path, payload.encode("utf-8"))

        try:
            yield replace
        finally:
            active = False


def upsert_domain_state_jsonl(
    ledger_path: str | Path,
    payload: dict[str, Any],
    *,
    key: dict[str, Any],
    existing_key_fn: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    unchanged_fn: Callable[[dict[str, Any], dict[str, Any]], bool] | None = None,
    merge_existing_fn: Callable[
        [dict[str, Any], dict[str, Any]], dict[str, Any]
    ]
    | None = None,
) -> dict[str, Any]:
    """Upsert a payload into a JSONL domain-state file by stable key."""

    if not isinstance(key, dict) or not key:
        raise ValueError("domain-state upsert key must be a non-empty dict")
    path = Path(ledger_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with locked_domain_state_jsonl(path) as replace:
        rows: list[dict[str, Any]] = []
        updated = False
        unchanged = False
        candidate = {**payload, "domain_state_key": key}
        if path.exists():
            for index, line in enumerate(
                path.read_text(encoding="utf-8").split("\n"), start=1
            ):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"invalid JSONL row {index} in domain-state ledger"
                    ) from exc
                row_key = row.get("domain_state_key") if isinstance(row, dict) else None
                if row_key is None and existing_key_fn is not None and isinstance(row, dict):
                    row_key = existing_key_fn(row)
                if isinstance(row, dict) and row_key == key:
                    if not updated:
                        merged_candidate = (
                            merge_existing_fn(row, candidate)
                            if merge_existing_fn is not None
                            else candidate
                        )
                        if unchanged_fn is not None and unchanged_fn(row, merged_candidate):
                            rows.append(row)
                            unchanged = True
                        else:
                            rows.append(merged_candidate)
                        updated = True
                    continue
                rows.append(row)
        if not updated:
            rows.append(candidate)

        if not unchanged:
            replace(rows)
    return {
        "status": "unchanged" if unchanged else "updated" if updated else "inserted",
        "write_performed": not unchanged,
        "row_count": len(rows),
        "ledger_key": key,
        "path_recorded": False,
    }

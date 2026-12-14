from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable

from .file_lock import exclusive_file_lock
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


def _expand_non_blank_path(raw: str | Path, *, field: str) -> Path:
    if isinstance(raw, Path):
        if not str(raw).strip():
            raise ValueError(f"{field} must be a non-empty path")
        candidate = raw
    else:
        text = str(raw)
        if not text.strip():
            raise ValueError(f"{field} must be a non-empty path")
        candidate = Path(text)
    try:
        return candidate.expanduser()
    except RuntimeError as exc:
        raise ValueError(
            f"invalid {field}: could not expand home directory"
        ) from exc


def validate_domain_state_directory(raw: str | Path, *, field: str = "project") -> Path:
    path = _expand_non_blank_path(raw, field=field)
    if path.is_symlink() and not path.is_dir():
        raise ValueError(
            f"{field} must be a directory, not a non-directory or broken symlink"
        )
    if path.exists() and not path.is_dir():
        raise ValueError(f"{field} must be a directory, not a file")
    for parent in path.parents:
        if parent.is_symlink() and not parent.is_dir():
            raise ValueError(
                f"{field} parent must be a directory, not a non-directory or broken symlink"
            )
        if parent.exists() and not parent.is_dir():
            raise ValueError(f"{field} parent must be a directory")
    return path


def validate_domain_state_file_path(
    raw: str | Path,
    *,
    field: str = "ledger_path",
) -> Path:
    path = _expand_non_blank_path(raw, field=field)
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{field} must not be a broken symlink")
    if path.is_dir():
        raise ValueError(f"{field} must be a file path, not a directory")
    for parent in path.parents:
        if parent.is_symlink() and not parent.is_dir():
            raise ValueError(
                f"{field} parent must be a directory, not a non-directory or broken symlink"
            )
        if parent.exists() and not parent.is_dir():
            raise ValueError(f"{field} parent must be a directory")
    return path


def default_domain_state_file_path(
    *,
    project: str | Path = ".",
    goal_id: str,
    domain_pack: str,
    filename: str,
) -> Path:
    """Return the project-local domain-state path for a goal and pack."""

    project_dir = validate_domain_state_directory(project, field="project")
    compact_goal_id = _domain_state_token(goal_id, field="goal_id")
    compact_pack = _domain_state_token(domain_pack, field="domain_pack")
    compact_filename = _domain_state_token(filename, field="filename")
    return (
        project_dir
        / ".loopx"
        / "domain-state"
        / compact_goal_id
        / compact_pack
        / compact_filename
    )


def _replace_domain_state_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    """Replace a ledger while its existing domain-state lock is held."""
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent,
        prefix=f"{path.name}.", suffix=".tmp", delete=False,
    ) as tmp_file:
        tmp_name = tmp_file.name
        tmp_file.write("".join(
            json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n"
            for row in rows
        ))
    try:
        os.replace(tmp_name, path)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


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
    path = validate_domain_state_file_path(ledger_path, field="ledger_path")
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(path):
        rows: list[dict[str, Any]] = []
        updated = False
        unchanged = False
        candidate = {**payload, "domain_state_key": key}
        if path.exists():
            try:
                existing_text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError("domain-state ledger must be valid UTF-8") from exc
            for index, line in enumerate(
                existing_text.split("\n"), start=1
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
            _replace_domain_state_jsonl(path, rows)
    return {
        "status": "unchanged" if unchanged else "updated" if updated else "inserted",
        "write_performed": not unchanged,
        "row_count": len(rows),
        "ledger_key": key,
        "path_recorded": False,
    }

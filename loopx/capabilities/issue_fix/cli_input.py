from __future__ import annotations

import codecs
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any


_MAX_INLINE_JSON_CHARS = 1_048_576
MAX_JSON_INPUT_BYTES = 1_048_576
MAX_JSONL_INPUT_BYTES = 16 * 1024 * 1024


def expand_user_path(raw: str | Path, *, field: str) -> Path:
    """Expand ``~`` safely without leaking local paths or raw RuntimeError."""

    text = os.fspath(raw) if isinstance(raw, Path) else str(raw)
    if "\0" in text:
        raise ValueError(f"{field} must not contain NUL bytes")
    if not text.strip():
        raise ValueError(f"{field} must not be empty")
    try:
        return Path(text).expanduser()
    except (OSError, RuntimeError, ValueError):
        raise ValueError(f"{field} could not resolve user home directory") from None


def read_bounded_stdin_text(*, max_bytes: int, label: str) -> str:
    """Read stdin text with a strict encoded byte bound."""

    encoding = getattr(sys.stdin, "encoding", None) or "utf-8"
    errors = getattr(sys.stdin, "errors", None) or "surrogatepass"
    encoder = codecs.getincrementalencoder(encoding)(errors)
    chunks: list[str] = []
    consumed = 0
    while consumed <= max_bytes:
        chunk = sys.stdin.read(max(1, (max_bytes + 1 - consumed) // 4))
        if not chunk:
            consumed += len(encoder.encode("", final=True))
            break
        chunks.append(chunk)
        consumed += len(encoder.encode(chunk))
    if consumed > max_bytes:
        raise ValueError(f"{label} exceeds the {max_bytes}-byte limit")
    return "".join(chunks)


def read_bounded_regular_file_text(
    path: Path,
    *,
    max_bytes: int,
    label: str,
    missing_message: str | None = None,
) -> str:
    """Read a regular UTF-8 file up to ``max_bytes`` without blocking on FIFOs."""

    try:
        lstat_result = os.lstat(path)
    except FileNotFoundError:
        raise ValueError(missing_message or f"{label} does not exist") from None
    except NotADirectoryError:
        raise ValueError(f"{label} has a non-directory parent path") from None
    except OSError:
        raise ValueError(f"could not access {label}") from None

    if stat.S_ISLNK(lstat_result.st_mode):
        try:
            os.stat(path)
        except FileNotFoundError:
            raise ValueError(f"{label} is a dangling symlink") from None
        except OSError:
            raise ValueError(f"could not access {label}") from None

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise ValueError(missing_message or f"{label} does not exist") from None
    except IsADirectoryError:
        raise ValueError(f"{label} must be a regular file") from None
    except OSError:
        raise ValueError(f"could not read {label}") from None

    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError(f"{label} must be a regular file")
        chunks: list[bytes] = []
        total = 0
        chunk_size = 65536
        while total <= max_bytes:
            remaining = max_bytes + 1 - total
            chunk = os.read(fd, min(chunk_size, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"{label} exceeds the {max_bytes}-byte limit")
        raw_bytes = b"".join(chunks)
    finally:
        os.close(fd)

    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{label} is not valid UTF-8") from None


def load_json_object(input_text: str) -> dict[str, Any]:
    if "\0" in input_text:
        raise ValueError("JSON input must not contain NUL bytes")
    if not input_text.strip():
        raise ValueError("JSON input must not be empty")
    stripped = input_text.lstrip()
    if input_text == "-":
        raw = read_bounded_stdin_text(
            max_bytes=MAX_JSON_INPUT_BYTES,
            label="JSON stdin input",
        )
    elif stripped.startswith(("{", "[")):
        if len(input_text) > _MAX_INLINE_JSON_CHARS:
            raise ValueError("inline JSON input exceeds the 1 MiB limit")
        raw = input_text
    else:
        resolved = expand_user_path(input_text, field="JSON input file")
        raw = read_bounded_regular_file_text(
            resolved,
            max_bytes=MAX_JSON_INPUT_BYTES,
            label="JSON input file",
            missing_message="could not read JSON input file",
        )
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError("JSON input is invalid") from None
    if not isinstance(payload, dict):
        raise ValueError("JSON input must contain an object")
    return payload


def load_jsonl_row(
    path: Path,
    *,
    repo: str,
    ref_field: str,
    ref_value: str,
) -> dict[str, Any]:
    raw_text = read_bounded_regular_file_text(
        path,
        max_bytes=MAX_JSONL_INPUT_BYTES,
        label=f"issue-fix domain-state source ({path.name})",
        missing_message=f"issue-fix domain-state source is missing: {path.name}",
    )
    match: dict[str, Any] | None = None
    for line_number, line in enumerate(raw_text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}:{line_number} is not valid JSON") from exc
        observation = row.get("observation") if isinstance(row, dict) else None
        if not isinstance(observation, dict):
            continue
        if (
            str(observation.get("repo") or "").strip() == repo
            and str(observation.get(ref_field) or "").strip() == ref_value
        ):
            match = row
    if match is None:
        raise ValueError(
            f"{path.name} has no row for repo={repo} {ref_field}={ref_value}"
        )
    return match


def load_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    raw_text = read_bounded_regular_file_text(
        path,
        max_bytes=MAX_JSONL_INPUT_BYTES,
        label=f"issue-fix domain-state source ({path.name})",
        missing_message=f"issue-fix domain-state source is missing: {path.name}",
    )
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(raw_text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}:{line_number} is not valid JSON") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path.name}:{line_number} must contain an object")
        rows.append(row)
    return rows

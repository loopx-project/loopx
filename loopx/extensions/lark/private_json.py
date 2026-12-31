from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from ...file_lock import write_json_atomic


def write_private_json_atomic(
    path: Path,
    payload: Mapping[str, Any],
) -> None:
    """Lark private-state JSON; kernel owner performs the atomic rename."""
    write_json_atomic(
        path,
        payload,
        mode=0o600,
        fsync_directory=True,
        indent=2,
    )


def inspect_state_path(
    path: Path,
    *,
    directory: bool = False,
) -> Literal["readable", "missing", "unavailable"]:
    """Inspect a local inbox state file or directory without following symlinks."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unavailable"
    if directory:
        return "readable" if stat.S_ISDIR(st.st_mode) else "unavailable"
    if not stat.S_ISREG(st.st_mode):
        return "unavailable"
    try:
        with path.open("rb"):
            pass
    except OSError:
        return "unavailable"
    return "readable"


def ledger_version(path: Path) -> tuple[int, ...] | None:
    if inspect_state_path(path.parent, directory=True) == "unavailable":
        raise ValueError("lark inbox evidence directory is invalid")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISDIR(info.st_mode):
        raise IsADirectoryError("lark inbox evidence path is a directory")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("lark inbox evidence file is invalid")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def read_receipt_ledger(
    inbox: Path, ledger: tuple[str, str], *, versions: dict[Path, tuple[int, ...] | None] | None = None,
) -> tuple[Path, dict[str, Any]]:
    relative, schema = ledger
    path = inbox / relative
    version = ledger_version(path)
    if versions is not None:
        versions[path] = version
    if version is None:
        return path, {"schema_version": schema, "receipts": {}}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != schema
        or not isinstance(payload.get("receipts"), dict)
    ):
        raise ValueError("lark receipt ledger is invalid")
    return path, payload

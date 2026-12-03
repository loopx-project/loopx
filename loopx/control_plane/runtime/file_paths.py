"""Native filesystem addresses without Goal discovery or routing dependencies."""

from __future__ import annotations

import os
from pathlib import Path, PurePath
from urllib.parse import quote


def windows_extended_path(path: Path) -> Path:
    """Address the same Windows file beyond MAX_PATH; leave other hosts alone."""
    if os.name != "nt":
        return path
    address = os.path.abspath(path)
    if address.startswith("\\\\?\\"):
        return Path(address)
    if address.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + address[2:])
    return Path("\\\\?\\" + address)


def sqlite_file_uri(path: PurePath) -> str:
    """Encode an absolute database path for SQLite's URI opening modes."""
    if path.is_absolute() and path.drive.startswith("\\\\?\\"):
        # Quoting the native name keeps the verbatim prefix in the URI path.
        return f"file:{quote(str(path), safe='')}"
    return path.as_uri()

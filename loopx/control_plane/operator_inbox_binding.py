from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
from typing import Any

from .regular_file_io import read_regular_file_bytes

BINDING_SCHEMA_VERSION = "operator_inbox_binding_v0"
_MAX_PRIVATE_CONFIG_BYTES = 1 * 1024 * 1024


def local_private_config_digest(
    *, project: str | Path, config_path: str | Path
) -> str | None:
    """Hash one project-local private config without returning its contents."""

    snapshot = local_private_config_snapshot(project=project, config_path=config_path)
    return snapshot[1] if snapshot is not None else None


def local_private_config_snapshot(
    *, project: str | Path, config_path: str | Path
) -> tuple[bytes, str] | None:
    """Return private bytes and their binding digest from the same local read."""

    root = Path(project).expanduser().resolve()
    relative = PurePosixPath(str(config_path or "").strip().replace("\\", "/"))
    if not relative.parts or relative.is_absolute() or ".." in relative.parts:
        return None
    try:
        path = (root / Path(*relative.parts)).resolve()
        path.relative_to(root)
        content = read_regular_file_bytes(
            path,
            max_bytes=_MAX_PRIVATE_CONFIG_BYTES,
            label="operator inbox private config",
            allow_hard_links=True,
        )
    except (OSError, ValueError, RuntimeError):
        return None
    return content, f"sha256:{hashlib.sha256(content).hexdigest()}"


def operator_inbox_binding(
    *,
    project: str | Path,
    config_path: str | Path,
    expected_digest: object = None,
) -> dict[str, Any]:
    """Return a public-safe config-binding status for one inbox owner lane."""

    expected = str(expected_digest or "").strip()
    actual = local_private_config_digest(project=project, config_path=config_path)
    if not expected:
        status = "unbound"
    elif actual is None:
        status = "unavailable"
    elif actual != expected:
        status = "drifted"
    else:
        status = "verified"
    return {
        "schema_version": BINDING_SCHEMA_VERSION,
        "status": status,
        "digest_recorded": bool(expected),
        "config_available": actual is not None,
        "binding_verified": status == "verified",
        "attention_required": status in {"drifted", "unavailable"},
        "private_config_returned": False,
        "config_digest_returned": False,
    }

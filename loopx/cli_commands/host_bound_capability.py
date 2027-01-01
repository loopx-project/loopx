"""Read the hard-spend capability a selected Host launcher ships as data."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..control_plane.turn_driver.command_validation import normalize_host_argv


HOST_BOUND_CAPABILITY_SCHEMA = "loopx_host_bound_capability_v0"
HOST_LAUNCHER_PROFILE_SCHEMA = "loopx_launcher_profile_v0"
HOST_BOUND_DECLARATION_SUFFIX = ".loopx-host-bound.json"
HOST_BOUND_READBACK_FIELD = "spend_launch_bound_readback"
HOST_BOUND_UNITS = {"tokens", "usd"}
HOST_BOUND_DECLARATION_MAX_BYTES = 64 * 1_024
HOST_BOUND_DECLARATION_KEYS = {
    "schema_version", "launcher", "argv_digest", "hard_bound", "readback_field",
}
HOST_BOUND_ENTRY_KEYS = {"unit", "max_amount"}


class HostBoundCapabilityUnavailable(ValueError):
    """The selected Host launcher ships no usable hard-bound declaration."""


def argv_digest(argv: Sequence[str]) -> str:
    """Digest one exact Host command, as the Host capture metadata does."""
    return hashlib.sha256(
        json.dumps(list(argv), ensure_ascii=True).encode("utf-8")
    ).hexdigest()


def launcher_profile_id(launcher: Path) -> str:
    """Return a stable, opaque identity for the launcher that applies a bound.

    The profile is the resolved launcher a Host bridge spawns. It deliberately
    excludes argv: the same launcher applies the same declared per-launch bound
    to every Turn, while the prompt and Turn id differ. Hashing keeps a local
    filesystem path out of the quota store record.
    """
    payload = json.dumps(
        {"schema_version": HOST_LAUNCHER_PROFILE_SCHEMA, "launcher": str(launcher)},
        ensure_ascii=True,
    ).encode("utf-8")
    return "launcher:" + hashlib.sha256(payload).hexdigest()


def _host_search_path(project_root: Path) -> str:
    """Return PATH as the Host process will interpret it.

    ``spawn`` starts the Host with ``cwd`` set to the Turn project, so an empty
    or relative PATH entry names a directory under the project, never the CLI's
    working directory. Resolving the launcher the same way keeps the launcher
    whose declaration we read identical to the one that runs.
    """
    return os.pathsep.join(
        str(project_root / entry) for entry in os.get_exec_path()
    )


def resolve_host_launcher(argv: Sequence[str], *, project_root: Path) -> Path:
    """Resolve the executable the Host bridge would spawn for this argv.

    A path with a separator resolves against the Turn project, the directory
    the Host process runs in. A bare name searches the project-relative PATH
    ``spawn`` uses, so a relative or empty PATH entry cannot pick a different
    launcher than the one whose declaration this check reads.
    """
    name = str(argv[0])
    candidate = Path(name)
    if not candidate.is_absolute():
        if os.path.dirname(name):
            candidate = project_root / candidate
        else:
            found = shutil.which(name, path=_host_search_path(project_root))
            if found is None:
                raise HostBoundCapabilityUnavailable(
                    "selected Host launcher is not a readable command file"
                )
            candidate = Path(found)
    # ``spawn`` execs the literal argv item, so a ``~`` here names a file in
    # the project rather than the operator's home directory. Expanding it
    # would certify a launcher the Host never runs.
    resolved = candidate.resolve()
    if not resolved.is_file():
        raise HostBoundCapabilityUnavailable(
            "selected Host launcher is not a readable command file"
        )
    if os.name != "nt" and not os.access(resolved, os.X_OK):
        raise HostBoundCapabilityUnavailable(
            "selected Host launcher is not executable"
        )
    return resolved


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise HostBoundCapabilityUnavailable(
                "selected Host bound declaration has a duplicate JSON key"
            )
        value[key] = item
    return value


def read_host_bound_declaration(launcher: Path) -> dict[str, Any]:
    """Read the capability the launcher ships as data, not as a CLI argument.

    A declaration lives beside the launcher and names this exact launcher and
    argv. LoopX only reads it; the operator cannot point at another command's
    declaration or restate the bound on the command line.
    """
    path = launcher.with_name(launcher.name + HOST_BOUND_DECLARATION_SUFFIX)
    if not path.is_file():
        raise HostBoundCapabilityUnavailable(
            "selected Host launcher ships no hard-bound capability declaration"
        )
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise HostBoundCapabilityUnavailable(
            "selected Host bound declaration cannot be read"
        ) from exc
    if size > HOST_BOUND_DECLARATION_MAX_BYTES:
        raise HostBoundCapabilityUnavailable(
            "selected Host bound declaration exceeds its size limit"
        )
    try:
        document = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object,
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HostBoundCapabilityUnavailable(
            "selected Host bound declaration is not valid UTF-8 JSON"
        ) from exc
    if not isinstance(document, dict):
        raise HostBoundCapabilityUnavailable(
            "selected Host bound declaration must be a JSON object"
        )
    if set(document) != HOST_BOUND_DECLARATION_KEYS:
        raise HostBoundCapabilityUnavailable(
            "selected Host bound declaration has missing or unknown fields"
        )
    if document.get("schema_version") != HOST_BOUND_CAPABILITY_SCHEMA:
        raise HostBoundCapabilityUnavailable(
            "selected Host bound declaration has an unknown schema"
        )
    if document.get("launcher") != str(launcher):
        raise HostBoundCapabilityUnavailable(
            "selected Host bound declaration names another launcher"
        )
    digest = document.get("argv_digest")
    if not isinstance(digest, str) or len(digest) != 64 or any(
        char not in "0123456789abcdef" for char in digest
    ):
        raise HostBoundCapabilityUnavailable(
            "selected Host bound declaration has an invalid argv digest"
        )
    if document.get("readback_field") != HOST_BOUND_READBACK_FIELD:
        raise HostBoundCapabilityUnavailable(
            "selected Host bound declaration does not name the result readback"
        )
    entries = document.get("hard_bound")
    if not isinstance(entries, list) or not entries:
        raise HostBoundCapabilityUnavailable(
            "selected Host bound declaration lists no hard-bound units"
        )
    hard_bound: dict[str, int | float] = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != HOST_BOUND_ENTRY_KEYS:
            raise HostBoundCapabilityUnavailable(
                "selected Host bound declaration has a malformed bound entry"
            )
        entry_unit = entry.get("unit")
        if entry_unit not in HOST_BOUND_UNITS or entry_unit in hard_bound:
            raise HostBoundCapabilityUnavailable(
                "selected Host bound declaration has an unknown or repeated unit"
            )
        amount = entry.get("max_amount")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount <= 0:
            raise HostBoundCapabilityUnavailable(
                "selected Host bound declaration max_amount must be positive"
            )
        if entry_unit == "tokens" and float(amount) != int(amount):
            raise HostBoundCapabilityUnavailable(
                "selected Host bound declaration token cap must be whole"
            )
        hard_bound[entry_unit] = int(amount) if entry_unit == "tokens" else float(amount)
    return {
        "schema_version": HOST_BOUND_CAPABILITY_SCHEMA,
        "launcher": str(launcher),
        "declaration": str(path),
        "argv_digest": digest,
        "hard_bound": hard_bound,
        "readback_field": HOST_BOUND_READBACK_FIELD,
    }


def host_bound_capability(argv: Sequence[str], *, project_root: Path) -> dict[str, Any]:
    """Confirm the selected launcher declares a bound this exact command applies."""
    items = normalize_host_argv(argv)
    launcher = resolve_host_launcher(items, project_root=project_root)
    declaration = read_host_bound_declaration(launcher)
    if declaration["argv_digest"] != argv_digest(items):
        raise HostBoundCapabilityUnavailable(
            "selected Host capability declaration does not cover this exact command"
        )
    return {**declaration, "launcher_profile": launcher_profile_id(launcher)}

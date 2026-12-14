"""Launch profile for ordinary DSH sessions managed by OAR."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
from typing import Any

from ...control_plane.operator_credential import OPERATOR_ENDPOINT_ENV_VAR
from ..oar_client import ensure_oar_execution_engine


def dsh_session_profile_digest(arguments: Mapping[str, Any]) -> str:
    """Keep the persisted OAR digest distinct from earlier SDK bindings."""
    ensure_oar_execution_engine()
    cordis = arguments.get("cordis")
    patch = Path(cordis).expanduser().resolve() if cordis is not None else None
    profile = {
        **{key: arguments[key] for key in ("provider", "model", "reasoning_effort", "max_tokens")},
        "engine": "oar-dsh-v0",
        "workspace": str(arguments["workspace"]),
        "dsh_home": str(arguments["session_root"]),
        "runtime_bin": str(arguments["runtime_bin"]) if arguments.get("runtime_bin") else None,
        # Bind the resolved endpoint without retaining its URL or authentication.
        "endpoint": arguments["env"].get(OPERATOR_ENDPOINT_ENV_VAR, os.environ.get(OPERATOR_ENDPOINT_ENV_VAR)),
        "cordis": str(patch) if patch is not None else None,
        "cordis_digest": hashlib.sha256(patch.read_bytes()).hexdigest() if patch is not None else None,
    }
    return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


def _sdk_project_key(workspace: str) -> str:
    # DSH JSONL projectKey escapes UTF-16 code units and truncates the slug.
    # Its lossy directory name can veto a new launch, never authorize resume.
    encoded = workspace.encode("utf-16-be", errors="surrogatepass")
    slug = []
    separator = False
    for (unit,) in struct.iter_unpack(">H", encoded):
        char = chr(unit)
        if char in "/\\:":
            if not separator:
                slug.append("-")
            separator = True
        else:
            separator = False
            slug.append(char if char.isascii() and (char.isalnum() or char in "._-") else f"~{unit:04X}")
    return "--" + ("".join(slug).lstrip("-") or "root")[:251] + "--"


def has_unbound_sdk_history(arguments: Mapping[str, Any]) -> bool:
    """Check only the native location for the adapter-derived legacy Todo ID."""
    native_id = arguments.get("session_id")
    if not isinstance(native_id, str) or not re.fullmatch(r"dsh-lineage-v[12]-[0-9a-f]{64}", native_id):
        return False
    directory = Path(arguments["session_root"])
    try:
        for part in ("sessions", _sdk_project_key(str(arguments["workspace"])), native_id):
            directory /= part
            if not stat.S_ISDIR(directory.lstat().st_mode):
                return True
        for filename in ("session.v3.jsonl", "session.v3.jsonl.zstd", "session.v4.jsonl", "session.v4.jsonl.zstd"):
            try:
                (directory / filename).lstat()
            except FileNotFoundError:
                continue
            return True
    except FileNotFoundError:
        return False
    except OSError:
        # An unreadable or ambiguous location is not proof of a new lineage.
        return True
    return False

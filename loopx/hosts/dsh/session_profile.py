"""Launch profile for ordinary DSH sessions managed by OAR."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import os
from pathlib import Path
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

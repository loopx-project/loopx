"""The bundled DSH SDK profile used to bind and restore ordinary sessions."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
from importlib import import_module
from importlib.metadata import version
import json
import os
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from ...control_plane.operator_credential import OPERATOR_ENDPOINT_ENV_VAR
from ..dsh_capabilities import DSH_HOST_CAPABILITIES

_BUNDLED_DSH_DISTRIBUTIONS = ("deepseek-harness-sdk", "deepseek-harness-runtime-bin")


def new_dsh_session_id(lineage_id: str) -> str:
    return f"{lineage_id}-{uuid4().hex}"


def dsh_session_id_matches_lineage(session_id: str, lineage_id: str) -> bool:
    """Older SDK bindings used the lineage ID without a per-launch suffix."""
    return re.fullmatch(re.escape(lineage_id) + r"(?:-[0-9a-f]{32})?", session_id) is not None


def restorable_sdk_versions() -> dict[str, str] | None:
    try:
        versions = {name: version(name) for name in _BUNDLED_DSH_DISTRIBUTIONS}
        if len(set(versions.values())) != 1:
            return None
        sdk = import_module("deepseek_harness")
    except ImportError:
        return None
    harness = getattr(sdk, "DeepSeekHarness", None)
    if not callable(getattr(harness, "resume_session", None)):
        return None

    return versions


def dsh_session_profile_digest(arguments: Mapping[str, Any]) -> str | None:
    """Bind the exact installed SDK and runtime when the SDK supports restore."""
    if arguments.get("runtime_bin") is not None or not DSH_HOST_CAPABILITIES.supports("session_identity_binding"):
        return None
    versions = restorable_sdk_versions()
    if versions is None:
        return None

    cordis = arguments.get("cordis")
    patch = Path(cordis).expanduser().resolve() if cordis is not None else None
    # Keep the canonical pre-existing profile shape so a compatible installed
    # SDK pair can use a receipt issued by an earlier LoopX version.
    profile = {
        **{key: arguments[key] for key in ("provider", "model", "reasoning_effort", "max_tokens")},
        "workspace": str(arguments["workspace"]),
        "dsh_home": str(arguments["session_root"]),
        # Bind the resolved endpoint without retaining its URL or authentication.
        "endpoint": arguments["env"].get(OPERATOR_ENDPOINT_ENV_VAR, os.environ.get(OPERATOR_ENDPOINT_ENV_VAR)),
        "cordis": str(patch) if patch is not None else None,
        "cordis_digest": hashlib.sha256(patch.read_bytes()).hexdigest() if patch is not None else None,
        "versions": versions,
    }
    return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()

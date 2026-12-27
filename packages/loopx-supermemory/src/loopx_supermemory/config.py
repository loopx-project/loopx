"""Scope-isolated configuration for loopx-supermemory (Phase 1 recall-only).

Binds each (goal_id, goal_instance_id, agent_id) tuple to an immutable SHA-256
Supermemory v5 namespace (``^[a-zA-Z0-9_:-]{1,100}$``) so two Goals in the same
repository never share or leak memories.

Auth credentials are read from the extension's private data directory
(``LOOPX_EXTENSION_DATA``) so restricted host subprocesses do not need widened
environment-variable inheritance.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


PROFILE_SCHEMA = "loopx_supermemory_profile_v1"
DEFAULT_MAX_ITEMS = 5
PROTOCOL_MAX_ITEMS = 5
DEFAULT_MAX_TOKENS = 400
V5_NAMESPACE_RE = re.compile(r"^[a-zA-Z0-9_:-]{1,100}$")


@dataclass(frozen=True)
class Profile:
    goal_id: str
    goal_instance_id: str | None
    agent_id: str
    namespace: str
    endpoint: str | None
    api_key_env: str
    private_api_key: str | None = field(default=None, repr=False)
    max_items: int = DEFAULT_MAX_ITEMS
    max_tokens: int = DEFAULT_MAX_TOKENS
    recall_only: bool = True

    def api_key(self) -> str | None:
        if self.private_api_key:
            return self.private_api_key
        return os.environ.get(self.api_key_env) or None


def derive_namespace(goal_id: str, goal_instance_id: str | None, agent_id: str) -> str:
    """Derive a collision-resistant, path-safe namespace bound to one Goal/Agent instance."""
    if not goal_id.strip() or not agent_id.strip():
        raise ValueError("goal_id and agent_id must be non-empty strings")
    payload = json.dumps(
        {
            "goal_id": goal_id,
            "goal_instance_id": goal_instance_id,
            "agent_id": agent_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
    ns = f"lx-sm-{digest}"
    if not V5_NAMESPACE_RE.fullmatch(ns):
        raise ValueError("derived namespace violates Supermemory v5 path pattern")
    return ns


def _read_config_file(directory: Path) -> dict[str, Any]:
    cfg_path = directory / "supermemory.json"
    if cfg_path.is_symlink():
        raise ValueError("config symlink refused")
    if not cfg_path.exists():
        return {}
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("supermemory.json must be a JSON object")
    return raw


def _read_private_api_key(directory: Path, raw: dict[str, Any]) -> str | None:
    inline = raw.get("api_key")
    if isinstance(inline, str) and inline.strip():
        return inline.strip()
    key_file = raw.get("api_key_file")
    if isinstance(key_file, str) and key_file.strip():
        name = key_file.strip()
        if Path(name).name != name or name in (".", ".."):
            raise ValueError("api_key_file must be a single filename inside extension data directory")
        candidate = directory / name
        if candidate.is_symlink():
            raise ValueError("api_key_file symlink refused")
        if candidate.exists():
            text = candidate.read_text(encoding="utf-8").strip()
            return text or None
    default_secret = directory / "supermemory.key"
    if default_secret.is_symlink():
        raise ValueError("default key file symlink refused")
    if default_secret.exists():
        text = default_secret.read_text(encoding="utf-8").strip()
        return text or None
    return None


def load_profile(
    directory: Path,
    goal_id: str,
    agent_id: str,
    goal_instance_id: str | None,
) -> Profile:
    """Load profile metadata without exposing secrets or allowing cross-Goal overrides."""
    raw = _read_config_file(directory)
    if raw and raw.get("schema_version") not in (None, PROFILE_SCHEMA):
        raise ValueError("unsupported supermemory profile schema_version")
    endpoint = raw.get("endpoint")
    if endpoint is not None and (not isinstance(endpoint, str) or not endpoint.startswith(("https://", "http://"))):
        raise ValueError("invalid endpoint")
    api_key_env = raw.get("api_key_env", "SUPERMEMORY_API_KEY")
    if not isinstance(api_key_env, str) or not api_key_env.strip():
        raise ValueError("invalid api_key_env")
    private_api_key = _read_private_api_key(directory, raw)
    max_items = raw.get("max_items", DEFAULT_MAX_ITEMS)
    max_tokens = raw.get("max_tokens", DEFAULT_MAX_TOKENS)
    if not isinstance(max_items, int) or isinstance(max_items, bool) or not (1 <= max_items <= PROTOCOL_MAX_ITEMS):
        raise ValueError(f"max_items must be an integer between 1 and {PROTOCOL_MAX_ITEMS}")
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or not (32 <= max_tokens <= 4096):
        raise ValueError("max_tokens must be an integer between 32 and 4096")
    return Profile(
        goal_id=goal_id,
        goal_instance_id=goal_instance_id,
        agent_id=agent_id,
        namespace=derive_namespace(goal_id, goal_instance_id, agent_id),
        endpoint=endpoint,
        api_key_env=api_key_env,
        private_api_key=private_api_key,
        max_items=max_items,
        max_tokens=max_tokens,
        # Phase 1 is strictly recall-only; write/capture requires explicit qualification.
        recall_only=True,
    )

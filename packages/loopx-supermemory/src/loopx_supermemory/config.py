"""Scope-isolated configuration for loopx-supermemory (Phase 1 recall-only).

Binds each (goal_id, goal_instance_id, agent_id) tuple to an immutable SHA-256
container tag so two Goals in the same repository never share or leak memories.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


PROFILE_SCHEMA = "loopx_supermemory_profile_v1"
DEFAULT_MAX_ITEMS = 6
DEFAULT_MAX_TOKENS = 400


@dataclass(frozen=True)
class Profile:
    goal_id: str
    goal_instance_id: str | None
    agent_id: str
    namespace: str
    endpoint: str | None
    api_key_env: str
    max_items: int = DEFAULT_MAX_ITEMS
    max_tokens: int = DEFAULT_MAX_TOKENS
    recall_only: bool = True

    def api_key(self) -> str | None:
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
    return f"lx-sm-{digest}"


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
    max_items = raw.get("max_items", DEFAULT_MAX_ITEMS)
    max_tokens = raw.get("max_tokens", DEFAULT_MAX_TOKENS)
    if not isinstance(max_items, int) or not (1 <= max_items <= 32):
        raise ValueError("max_items must be an integer between 1 and 32")
    if not isinstance(max_tokens, int) or not (32 <= max_tokens <= 4096):
        raise ValueError("max_tokens must be an integer between 32 and 4096")
    return Profile(
        goal_id=goal_id,
        goal_instance_id=goal_instance_id,
        agent_id=agent_id,
        namespace=derive_namespace(goal_id, goal_instance_id, agent_id),
        endpoint=endpoint,
        api_key_env=api_key_env,
        max_items=max_items,
        max_tokens=max_tokens,
        # Phase 1 is strictly recall-only; write/capture requires explicit qualification.
        recall_only=True,
    )

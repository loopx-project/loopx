from __future__ import annotations

from typing import Any

from .contract import (
    TURN_MEMORY_CAPABILITY_ID,
    TURN_MEMORY_PROVIDER_PROTOCOL,
    TURN_MEMORY_RECALL_SCHEMA,
    TURN_MEMORY_SYNC_SCHEMA,
)

TURN_MEMORY_CATALOG_ENTRY: dict[str, Any] = {
    "id": TURN_MEMORY_CAPABILITY_ID,
    "origin": "builtin",
    "visibility": "public",
    "provider_id": "loopx-core",
    "documentation": {
        "source_root": "loopx/capabilities/turn_memory",
        "site_root": "capabilities/turn-memory",
        "canonical": "README.md",
    },
    "title": "Automatic Turn memory",
    "status": "active-preview",
    "default_enabled": False,
    "real_world_anchor": (
        "automatic cross-turn preference and episodic memory across both quota plugin turns and managed turns"
    ),
    "user_value": (
        "Automatically recall standing preferences and relevant prior turn context before work starts, "
        "and automatically archive and distill completed turns and group feedback into pluggable memory providers."
    ),
    "entry_command": "loopx capability show turn-memory --format json",
    "commands": [
        {
            "command": "loopx capability show turn-memory --format json",
            "purpose": "Inspect the turn-memory domain capability contract, protocols, and boundaries.",
            "write_boundary": "read-only capability catalog inspection",
        },
        {
            "command": "loopx machine-config show --namespace openviking_managed_turn --format json",
            "purpose": "Inspect effective machine-level settings for the built-in OpenViking provider.",
            "write_boundary": "read-only machine configuration readback",
        },
    ],
    "implemented_protocols": [
        {
            "schema_version": TURN_MEMORY_PROVIDER_PROTOCOL,
            "module": "loopx.capabilities.turn_memory.contract",
            "doc": "loopx/capabilities/turn_memory/README.md",
        },
        {
            "schema_version": TURN_MEMORY_RECALL_SCHEMA,
            "module": "loopx.capabilities.turn_memory.hooks",
            "doc": "loopx/capabilities/turn_memory/README.md",
        },
        {
            "schema_version": TURN_MEMORY_SYNC_SCHEMA,
            "module": "loopx.capabilities.turn_memory.hooks",
            "doc": "loopx/capabilities/turn_memory/README.md",
        },
    ],
    "smokes": [
        "python -m pytest tests/capabilities/test_turn_memory_capability.py -q",
        "python -m pytest tests/extensions/test_openviking_managed_turn.py -q",
    ],
    "docs": ["loopx/capabilities/turn_memory/README.md"],
    "boundaries": [
        "Disabled by default until a memory provider is explicitly enabled in machine configuration.",
        "Core capabilities and CLI commands depend only on TurnMemoryProvider, never on a hardcoded external backend.",
        "Recalled context is strictly advisory and grants no Goal, Todo, write-scope, or approval authority.",
        "Provider timeouts and failures fail open within bounded monotonic deadlines without blocking Turn completion.",
        "Agent private tenants and Goal-shared convention scopes remain strictly tenant-isolated and never leak across Goals.",
    ],
    "next_real_step": (
        "Qualify automatic preference distillation and Goal-shared recall latency across multi-agent workloads."
    ),
}

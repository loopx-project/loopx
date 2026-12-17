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
    "title": "Scoped turn memory",
    "status": "active-preview",
    "default_enabled": False,
    "real_world_anchor": (
        "previous outcomes for the same Goal instance and Agent on Quota and managed Turns"
    ),
    "user_value": (
        "Recall relevant observations before work and optionally send completed exchanges to an installed provider. "
        "Choose which Agents and channels participate."
    ),
    "entry_command": "loopx capability show turn-memory --format json",
    "commands": [
        {
            "command": "loopx capability show turn-memory --format json",
            "purpose": "Inspect the turn-memory domain capability contract, protocols, and boundaries.",
            "write_boundary": "read-only capability catalog inspection",
        },
        {
            "command": "loopx machine-config inspect --format json",
            "purpose": "Inspect the machine configuration and turn memory binding count.",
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
        "Off by default. Local bindings choose one installed extension per exact Goal instance and Agent.",
        "Recall and each capture source require separate consent and verified runtime permissions.",
        "Only bounded advisory items enter context. They grant no action, approval or preference authority.",
        "Failed delivery preserves the underlying settlement. Spending quota never triggers delivery.",
    ],
    "next_real_step": "Compare accepted outcomes, stale suggestions and memory costs against a matched disabled run.",
}

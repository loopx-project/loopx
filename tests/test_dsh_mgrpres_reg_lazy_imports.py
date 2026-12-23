from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.chat.dsh",
        [
            "loopx.hosts.dsh.turn_host_adapter",
            "loopx.hosts.oar_client",
            "loopx.hosts.oar_deadline",
            "loopx.chat.oar_turn",
        ],
        "DshChatAdapter",
        270,
    ),
    (
        "loopx.capabilities.manager_context.presentation",
        [
            "loopx.chat",
        ],
        "project_collaboration",
        80,
    ),
    (
        "loopx.control_plane.status.registry_health_projection",
        [
            "loopx.history",
            "loopx.paths",
            "loopx.registry",
            "loopx.control_plane.goals.global_registry_health",
            "loopx.control_plane.work_items.attention_item",
            "loopx.control_plane.work_items.attention_queue",
        ],
        "collect_global_registry_health",
        15,
    ),
]


def test_dsh_mgrpres_reg_modules_defer_heavy_imports() -> None:
    for module_name, forbidden, attr_name, max_mods in CASES:
        probe = f"""
import importlib, json, sys
mod = importlib.import_module({module_name!r})
print(json.dumps({{
    "callable": callable(getattr(mod, {attr_name!r})),
    "leaked": [item for item in {forbidden!r} if item in sys.modules],
    "loopx_mods": len([item for item in sys.modules if item.startswith("loopx.")]),
}}))
"""
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        assert data["callable"] is True
        assert data["leaked"] == [], f"{module_name} eagerly loaded {data['leaked']}"
        assert data["loopx_mods"] <= max_mods, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_dsh_mgrpres_reg_lazy_getattr_exports_resolve() -> None:
    from loopx.capabilities.manager_context import presentation
    from loopx.chat import dsh
    from loopx.control_plane.status import registry_health_projection

    assert callable(dsh.resolve_dsh_home)
    assert callable(presentation.redact_local_paths)
    assert callable(registry_health_projection.load_registry)

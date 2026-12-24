from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.cli_commands.quota_receipt",
        [
            "loopx.control_plane.quota.heartbeat_receipt",
            "loopx.control_plane.quota.settlement",
            "loopx.history",
            "loopx.paths",
            "loopx.registry",
            "loopx.rollout_event_log",
            "loopx.turn_identity",
        ],
        "read_quota_receipt",
    ),
    (
        "loopx.cli_commands.post_writeback",
        [
            "loopx.control_plane.capability_hooks",
            "loopx.control_plane.post_writeback_composition_retry",
            "loopx.history",
            "loopx.paths",
        ],
        "dispatch_committed_cli_post_writeback_hooks",
    ),
    (
        "loopx.cli_commands.turn_inspection",
        [
            "loopx.control_plane.runtime.runtime_projection_route",
            "loopx.control_plane.runtime.status_projection_cache",
            "loopx.turn_identity",
            "loopx.cli_commands.turn_rendering",
        ],
        "handle_turn_journal_inspection",
    ),
]


def test_cli_hotpath_modules_defer_heavy_runtime_imports() -> None:
    for module_name, forbidden, fn_name in CASES:
        probe = f"""
import importlib, json, sys
mod = importlib.import_module({module_name!r})
print(json.dumps({{
    "callable": callable(getattr(mod, {fn_name!r})),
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
        assert data["loopx_mods"] <= 10, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_cli_hotpath_lazy_getattr_exports_resolve() -> None:
    from loopx.cli_commands import post_writeback, quota_receipt, turn_inspection

    assert callable(quota_receipt.find_heartbeat_receipt)
    assert callable(post_writeback.dispatch_post_writeback_hooks)
    assert callable(turn_inspection.render_loopx_turn_journal_inspection_markdown)

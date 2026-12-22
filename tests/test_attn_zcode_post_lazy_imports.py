from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.control_plane.status.goal_attention_projection",
        [
            "loopx.operator_gate",
            "loopx.control_plane.handoff.handoff_runs",
            "loopx.control_plane.runtime.session_runtime",
            "loopx.control_plane.work_items.attention_item",
            "loopx.control_plane.work_items.attention_routing",
            "loopx.control_plane.status.lifecycle_projection",
        ],
        "goal_attention",
    ),
    (
        "loopx.hosts.zcode_goal_mode.bridge",
        [
            "loopx.agent_registry",
            "loopx.host_loop_activation",
            "loopx.registry",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.goals.acceptance",
            "loopx.control_plane.runtime.goal_project_route",
        ],
        "zcode_goal_operation",
    ),
    (
        "loopx.refresh_state.post_commit",
        [
            "loopx.file_lock",
            "loopx.global_registry",
            "loopx.control_plane.goals.checkpoint_context_io",
            "loopx.control_plane.quota.codex_session_usage",
            "loopx.control_plane.quota.usage_collector",
            "loopx.control_plane.runtime.shared_runtime_refresh_projection",
        ],
        "sync_refresh_global_and_shared_projection",
    ),
]


def test_attn_zcode_post_modules_defer_heavy_imports() -> None:
    for module_name, forbidden, attr_name in CASES:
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
        assert data["loopx_mods"] <= 15, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_attn_zcode_post_lazy_getattr_exports_resolve() -> None:
    from loopx.control_plane.status import goal_attention_projection
    from loopx.hosts.zcode_goal_mode import bridge
    from loopx.refresh_state import post_commit

    assert callable(goal_attention_projection.latest_run)
    assert callable(bridge.load_goal_from_registry)
    assert callable(post_commit.sync_project_registry_to_global)

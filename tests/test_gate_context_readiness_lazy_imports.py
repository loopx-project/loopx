from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_fresh(code: str) -> dict[str, object]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONSAFEPATH"] = "1"
    proc = subprocess.run(
        # Keep editable installs of other checkouts out of module discovery.
        [sys.executable, "-S", "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_importing_gate_context_and_readiness_modules_defers_heavy_imports() -> None:
    result = _run_fresh(
        """
import importlib.util, json, sys
from loopx import (
    heartbeat_prequota,
    pr_review_merge_readiness,
    promotion_gate,
)
from loopx.hosts import goal_mode_context

assert importlib.util.find_spec("loopx.goal_mode_context") is None
forbidden = [
    "loopx.history",
    "loopx.paths",
    "loopx.pr_review",
    "loopx.capabilities.issue_fix.pr_gate_reconcile",
    "loopx.capabilities.pr_review_queue.github_source",
    "loopx.capabilities.pr_review_queue.merge_readiness",
    "loopx.capabilities.turn_start",
    "loopx.control_plane.capability_hooks",
    "loopx.control_plane.effect_runtime",
    "loopx.control_plane.projects.registry_codec",
    "loopx.control_plane.runtime.promotion_readiness",
    "loopx.control_plane.todos.list_readback",
]
print(json.dumps({
    "registry_dirs": list(goal_mode_context.REGISTRY_DIRS),
    "prequota_schema": heartbeat_prequota.HEARTBEAT_PRE_QUOTA_SCHEMA_VERSION,
    "gate_action": promotion_gate.PROMOTION_GATE_ACTION,
    "merge_callable": callable(pr_review_merge_readiness.build_pr_merge_readiness_packet),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert ".loopx" in result["registry_dirs"]
    assert result["prequota_schema"] == "heartbeat_pre_quota_v0"
    assert "canary-promotion-readiness-smoke.py" in str(result["gate_action"])
    assert result["merge_callable"] is True
    assert result["loaded_forbidden"] == []


def test_gate_context_and_readiness_lazy_reexports_preserve_identity() -> None:
    from loopx import (
        heartbeat_prequota,
        history,
        paths,
        pr_review_merge_readiness,
        promotion_gate,
    )
    from loopx.capabilities.pr_review_queue import merge_readiness
    from loopx.hosts import goal_mode_context

    assert goal_mode_context.load_registry is history.load_registry
    assert promotion_gate.load_registry is history.load_registry
    assert promotion_gate.resolve_runtime_root is paths.resolve_runtime_root
    assert heartbeat_prequota.resolve_runtime_root is paths.resolve_runtime_root
    assert (
        pr_review_merge_readiness.build_merge_readiness
        is merge_readiness.build_merge_readiness
    )
    for mod in (
        goal_mode_context,
        heartbeat_prequota,
        pr_review_merge_readiness,
        promotion_gate,
    ):
        try:
            getattr(mod, "__nonexistent_lazy_symbol__")
        except AttributeError:
            pass
        else:
            raise AssertionError("unknown attribute must raise AttributeError")

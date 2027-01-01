from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_fresh(code: str) -> dict[str, object]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONSAFEPATH"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_importing_hook_runtime_request_scope_and_collaboration_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx.control_plane import collaboration
from loopx.control_plane.hook_runtime.request_scope import current_hook_registry_snapshots

forbidden = [
    "loopx.control_plane.hook_runtime.contracts",
    "loopx.control_plane.hook_runtime.dispatch",
    "loopx.control_plane.hook_runtime.post_writeback",
    "loopx.control_plane.hook_runtime.turn_context",
    "loopx.control_plane.effect_runtime",
    "loopx.file_lock",
]
print(json.dumps({
    "snapshots": current_hook_registry_snapshots(),
    "collab_callable": callable(collaboration.conversation_scope),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["snapshots"] is None
    assert result["collab_callable"] is True
    assert result["loaded_forbidden"] == []


def test_hook_runtime_lazy_exports_preserve_exact_identity_and_all() -> None:
    from loopx.control_plane import hook_runtime
    from loopx.control_plane.hook_runtime import contracts, dispatch, post_writeback, request_scope, turn_context

    assert set(hook_runtime.__all__) == set(hook_runtime._EXPORTS)
    assert hook_runtime.hook_failure is contracts.hook_failure
    assert hook_runtime.dispatch_turn_start_hooks is dispatch.dispatch_turn_start_hooks
    assert hook_runtime.dispatch_post_writeback_hooks is post_writeback.dispatch_post_writeback_hooks
    assert hook_runtime.load_scoped_registry is request_scope.load_scoped_registry
    assert hook_runtime.project_turn_context is turn_context.project_turn_context
    try:
        getattr(hook_runtime, "__nonexistent_hook_runtime_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")

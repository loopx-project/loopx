from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.control_plane.todos.provider_create",
        [
            "loopx.agent_registry",
            "loopx.control_plane.coordination.authority_source_capture",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.todos.provider_projection",
        ],
        "create_canonical_todo_if_promoted",
    ),
    (
        "loopx.control_plane.todos.provider_projection",
        [
            "loopx.file_lock",
            "loopx.history",
            "loopx.control_plane.goals.state_resolution",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.effect_runtime",
        ],
        "project_current_canonical_todos",
    ),
    (
        "loopx.control_plane.goals.checkpoint_context_io",
        [
            "loopx.file_lock",
            "loopx.history",
            "loopx.paths",
            "loopx.registry",
            "loopx.runtime",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.quota.settlement",
        ],
        "read_checkpoint_context",
    ),
]


def test_todos_and_checkpoint_io_modules_defer_heavy_imports() -> None:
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
        assert data["loopx_mods"] <= 15, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_todos_and_checkpoint_io_lazy_getattr_and_monkeypatch(monkeypatch) -> None:
    from loopx.control_plane.goals import checkpoint_context_io
    from loopx.control_plane.todos import provider_create, provider_projection

    assert callable(provider_create.effect_runtime_result)
    assert callable(provider_projection.load_registry)
    assert callable(checkpoint_context_io.effect_runtime_result)

    sentinel = object()
    monkeypatch.setattr(provider_create, "effect_runtime_result", sentinel)
    assert provider_create._resolve("effect_runtime_result") is sentinel
